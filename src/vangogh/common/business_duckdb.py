"""业务侧只读 DuckDB 的连接管理：按文件 inode 分代共享实例。

为什么不直接 ``duckdb.connect(path, read_only=True)``
-----------------------------------------------------
DuckDB Python 驱动按**路径**缓存数据库实例：进程里只要还有一个指向该路径的连接没关
（典型是查询超时后 ``asyncio.wait_for`` 放弃等待、线程池里的查询仍在跑），新的
``connect(path)`` 就复用这个旧实例。同步任务用「写新文件再 rename 覆盖」更新业务库时，
旧实例拿着的是已删除的旧 inode——网关会一直读旧数据，旧文件占的磁盘也释放不掉。

做法
----
自己维护实例缓存，键是文件的 ``(st_dev, st_ino)``：

- 同一份文件：并发查询共用同一个实例（一个内存池、一个线程池），每个查询派生一个
  cursor——内存占用与 DuckDB 自带的按路径复用相同；
- 文件被替换（inode 变了）：新查询建新一代实例，旧代移出缓存，等其上查询全部结束即关闭；
- 引用计数归零即关闭，不常驻持锁，与原先「用完即关」一致。

实例用 ``connect(':memory:')`` + ``ATTACH ... (READ_ONLY)`` 创建，绕开按路径的缓存；
溢出临时目录显式设回 ``<库文件>.tmp``，与 ``connect(path)`` 时的位置一致。

超时：``run_with_timeout`` 在 ``asyncio.wait_for`` 超时后对 cursor 调 ``interrupt()``，
让查询线程尽快结束、归还引用——否则失控查询会一直拖住旧一代实例与已删除的旧文件。
"""
from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

import duckdb

from vangogh.common.config import BusinessDuckdbCfg, get_config
from vangogh.common.errors import BusinessDbUnavailable, QueryTimeout

T = TypeVar("T")


@dataclass
class _Gen:
    key: tuple[int, int]  # (st_dev, st_ino)
    root: duckdb.DuckDBPyConnection
    refs: int = 0


_lock = threading.Lock()
_current: dict[str, _Gen] = {}


# :memory: 实例里已占用 / 保留的库名，ATTACH 不能用
_RESERVED_CATALOGS = frozenset({"memory", "system", "temp", "main"})


def _catalog_ident(path: str) -> str:
    """ATTACH 别名，已加双引号。

    取文件名去扩展名，与 ``connect(path)`` 时的库名一致；撞上保留名时退回固定别名。
    """
    stem = Path(path).stem
    if stem.lower() in _RESERVED_CATALOGS:
        stem = "business_db"
    return '"' + stem.replace('"', '""') + '"'


def _open_generation(path: str, key: tuple[int, int], cfg: BusinessDuckdbCfg) -> _Gen:
    # :memory: 实例默认溢出到进程工作目录的 ./.tmp；设回库文件旁，落在数据盘上
    config: dict[str, str | bool | int | float | list[str]] = {"temp_directory": path + ".tmp"}
    if cfg.memory_limit:
        config["memory_limit"] = cfg.memory_limit
    if cfg.threads:
        config["threads"] = cfg.threads
    root = duckdb.connect(":memory:", config=config)
    try:
        quoted = path.replace("'", "''")
        root.execute(f"ATTACH '{quoted}' AS {_catalog_ident(path)} (READ_ONLY)")
    except BaseException:
        root.close()
        raise
    return _Gen(key=key, root=root)


def _acquire(path: str, cfg: BusinessDuckdbCfg) -> tuple[_Gen, duckdb.DuckDBPyConnection]:
    st = os.stat(path)
    key = (st.st_dev, st.st_ino)
    with _lock:
        gen = _current.get(path)
        if gen is not None and gen.key != key:
            # 文件已被替换：旧代移出缓存，由其上最后一个查询在 _release 里关闭
            del _current[path]
            gen = None
        if gen is None:
            # 持锁建实例：并发首查只建一代，避免多个内存池并存
            gen = _open_generation(path, key, cfg)
            _current[path] = gen
        # cursor 也在锁内派生：避免多线程同时在同一个 root 上调 cursor()
        cur = gen.root.cursor()
        gen.refs += 1
        return gen, cur


def _release(path: str, gen: _Gen) -> None:
    with _lock:
        gen.refs -= 1
        if gen.refs > 0:
            return
        if _current.get(path) is gen:
            del _current[path]
    # 释放内存池可能较慢，放到锁外，避免阻塞其它查询
    gen.root.close()


class QueryCancel:
    """跨线程取消句柄：查询线程登记 cursor，超时方调 ``cancel()`` 中断它。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cur: duckdb.DuckDBPyConnection | None = None
        self._cancelled = False

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            if self._cur is not None:
                self._cur.interrupt()

    def _register(self, cur: duckdb.DuckDBPyConnection | None) -> None:
        with self._lock:
            if cur is not None and self._cancelled:
                raise QueryTimeout()  # 拿到 cursor 前已超时：不再开始查询
            self._cur = cur


async def run_with_timeout(
    fn: Callable[..., T], *args: Any, timeout_s: float
) -> T:
    """在线程池里跑 ``fn(*args, cancel)``；超时则中断查询并抛 ``TimeoutError``。

    ``fn`` 需把收到的 ``cancel`` 传给 ``business_cursor(cancel)``。
    """
    cancel = QueryCancel()
    try:
        return await asyncio.wait_for(asyncio.to_thread(fn, *args, cancel), timeout=timeout_s)
    except TimeoutError:  # 3.11+ 中 asyncio.TimeoutError 即内置 TimeoutError
        cancel.cancel()
        raise


@contextmanager
def business_cursor(cancel: QueryCancel | None = None) -> Iterator[duckdb.DuckDBPyConnection]:
    """取一个指向业务库**当前文件**的只读 cursor，用完自动归还。

    库路径、``memory_limit`` / ``threads`` 读 ``[business_duckdb]`` 配置。
    未配置或打开失败（文件不存在 / 无权限 / 配置值非法 / 挂载失败）抛
    ``BusinessDbUnavailable``；查询期的 DuckDB 异常原样上抛，由调用方翻译。
    """
    cfg = get_config().business_duckdb
    path = cfg.database
    if not path:
        raise BusinessDbUnavailable(
            "business_duckdb.database 未配置；请在 config.ini 写入 .duckdb 文件路径"
        )
    try:
        gen, cur = _acquire(path, cfg)
    except (OSError, duckdb.Error) as e:
        # 打开阶段的任何失败都是数据源问题，不能让调用方当成用户 SQL 写错
        reason = str(e).splitlines()[0][:120] if str(e) else type(e).__name__
        raise BusinessDbUnavailable(f"无法以只读模式打开业务 DuckDB: {path}: {reason}") from e
    try:
        if cancel is not None:
            cancel._register(cur)
        cur.execute(f"USE {_catalog_ident(path)}")  # USE 是连接级设置，每个 cursor 都要设
        yield cur
    finally:
        if cancel is not None:
            cancel._register(None)
        cur.close()
        _release(path, gen)
