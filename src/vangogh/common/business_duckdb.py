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
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

import duckdb

from vangogh.common.business_values import normalize_rows
from vangogh.common.config import BusinessDuckdbCfg, get_config
from vangogh.common.errors import (
    BackendColumnMissing,
    BackendSqlError,
    BackendTableMissing,
    BusinessDbUnavailable,
    QueryTimeout,
    VangoghError,
)
from vangogh.common.logging import get_logger

log = get_logger(__name__)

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

    调用方被取消（客户端断开，见 gateway/cancellation）时同样中断查询，不让它白跑到超时。

    ``fn`` 需把收到的 ``cancel`` 传给 ``business_cursor(cancel)``。
    """
    cancel = QueryCancel()
    try:
        return await asyncio.wait_for(asyncio.to_thread(fn, *args, cancel), timeout=timeout_s)
    except (TimeoutError, asyncio.CancelledError):  # 3.11+ asyncio.TimeoutError 即内置 TimeoutError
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


# ---------------- 统一引擎接口（见 business_store）----------------

# DuckDB 错误消息正则。CatalogException 文案稳定（"Table with name X does not exist!"），
# BinderException 在列缺失场景为 'Referenced column "X" not found'；二者解析失败时
# 兜回 BackendSqlError，调用方拿到引擎消息片段，不会再看到 INTERNAL_ERROR。
_RE_TABLE_MISSING = re.compile(
    r'Table with name "?([A-Za-z0-9_.]+)"? does not exist'
)
_RE_COLUMN_MISSING = re.compile(r'Referenced column "([^"]+)" not found')
# 列**带表/别名前缀**时 DuckDB 换一种文案：'Values list "s" does not have a column
# named "gmv"'。两种都要认——受限表重写把表换成子查询后，`s.gmv` 这类
# 最常见的写法走的正是这一条；漏掉它，禁列会以一句无法归类的 BackendSqlError 冒出来，
# query_service._reclassify_denied_column 也就认不出该翻成 FORBIDDEN_COLUMN。
_RE_COLUMN_MISSING_QUALIFIED = re.compile(
    r'"([^"]+)" does not have a column named "([^"]+)"'
)


def translate_duckdb_error(exc: BaseException) -> VangoghError:
    """把 DuckDB 异常翻译为可枚举的 VangoghError。

    匹配优先级：
      1. CatalogException + "Table with name X does not exist" → BackendTableMissing(X)
      2. BinderException  + 'Referenced column "X" not found'  → BackendColumnMissing(X)
         BinderException  + '"a" does not have a column named "X"' → BackendColumnMissing(X, a)
      3. ParserException / 其余 BinderException / CatalogException → BackendSqlError
      4. ConnectionException / IOException                         → BusinessDbUnavailable
      5. 其它 duckdb.Error                                         → BackendSqlError 兜底
    """
    msg = str(exc)
    if isinstance(exc, duckdb.CatalogException):
        m = _RE_TABLE_MISSING.search(msg)
        if m:
            return BackendTableMissing(m.group(1))
        return BackendSqlError(msg)
    if isinstance(exc, duckdb.BinderException):
        m = _RE_COLUMN_MISSING.search(msg)
        if m:
            return BackendColumnMissing(m.group(1))
        mq = _RE_COLUMN_MISSING_QUALIFIED.search(msg)
        if mq:
            return BackendColumnMissing(mq.group(2), mq.group(1))
        return BackendSqlError(msg)
    if isinstance(exc, duckdb.ParserException):
        return BackendSqlError(msg)
    if isinstance(exc, (duckdb.ConnectionException, duckdb.IOException)):
        return BusinessDbUnavailable(f"业务 DuckDB 不可用: {msg.splitlines()[0][:120]}")
    if isinstance(exc, duckdb.Error):
        return BackendSqlError(msg)
    return BackendSqlError(msg)


def _run_select_sync(
    sql: str, args: list[Any] | None, max_rows: int | None, cancel: QueryCancel | None = None
) -> tuple[list[str], list[list[Any]], bool]:
    with business_cursor(cancel) as cur:
        cur.execute(sql, args) if args else cur.execute(sql)
        cols = [d[0] for d in (cur.description or [])]
        if max_rows is None:
            return cols, normalize_rows(cur.fetchall()), False
        # 多取一行判断截断：不改写用户 SQL，也不把整个结果集读进内存
        rows = cur.fetchmany(max_rows + 1)
        return cols, normalize_rows(rows[:max_rows]), len(rows) > max_rows


async def run_select(
    sql: str,
    args: tuple[Any, ...] | list[Any] | None = None,
    *,
    max_rows: int | None = None,
    discard_conn: bool = False,
) -> tuple[list[str], list[list[Any]], bool]:
    """执行一条只读 SQL，返回 ``(columns, rows, truncated)``。

    业务库以 ``ATTACH ... (READ_ONLY)`` 挂载，写入 / DDL 被引擎拒绝。``discard_conn`` 只为与
    MySQL 引擎同签名：每次查询本就用独立 cursor、用完即关，没有会话状态会留给下一次查询。
    """
    timeout_s = get_config().business_duckdb.query_timeout_ms / 1000
    try:
        return await run_with_timeout(
            _run_select_sync, sql, list(args) if args else None, max_rows, timeout_s=timeout_s
        )
    except TimeoutError as e:
        log.warning(
            "business_duckdb_query_timeout_interrupted",
            timeout_s=timeout_s,
            sql_preview=sql[:200].replace("\n", " "),
        )
        raise QueryTimeout() from e
    except duckdb.Error as e:
        raise translate_duckdb_error(e) from e


async def list_tables() -> list[dict[str, str]]:
    """``allowed_schemas`` 范围内的全部基表，按 (schema, name) 升序。

    ``allowed_schemas`` 为空时返回 ``[]``：显式约束，不退化到列全库，避免跨 schema 信息泄漏。
    """
    allowed = list(get_config().business_duckdb.allowed_schemas or [])
    if not allowed:
        return []
    marks = ",".join(["?"] * len(allowed))
    _cols, rows, _t = await run_select(
        "SELECT table_schema, table_name FROM information_schema.tables "
        "WHERE table_catalog = current_database() AND table_type = 'BASE TABLE' "
        f"AND table_schema IN ({marks}) ORDER BY table_schema, table_name",
        allowed,
    )
    return [{"name": name, "schema": schema} for schema, name in rows]


async def reflect_columns(tables: list[str]) -> dict[str, list[dict[str, Any]]]:
    """按表反射列定义；只看 ``allowed_schemas``，同名表取字典序靠前的 schema（与 list_tables 一致）。列注释预填 ``cn_name``。"""
    allowed = list(get_config().business_duckdb.allowed_schemas or [])
    if not tables or not allowed:
        return {}
    _cols, rows, _t = await run_select(
        "SELECT schema_name, table_name, column_name, data_type, is_nullable, comment "
        "FROM duckdb_columns() WHERE database_name = current_database() "
        f"AND schema_name IN ({','.join(['?'] * len(allowed))}) "
        f"AND table_name IN ({','.join(['?'] * len(tables))}) "
        "ORDER BY table_name, column_index",
        [*allowed, *tables],
    )
    owner: dict[str, str] = {}
    for schema, tbl, *_rest in rows:
        owner[tbl] = min(schema, owner.get(tbl, schema))
    out: dict[str, list[dict[str, Any]]] = {}
    for schema, tbl, cname, ctype, nullable, comment in rows:
        if owner[tbl] != schema:
            continue
        out.setdefault(tbl, []).append(
            {
                "name": cname,
                "type": ctype,
                "cn_name": (comment or "").strip(),
                "semantic": "",
                "masked": False,
                "nullable": bool(nullable),
            }
        )
    return out


async def close_pools() -> None:
    """实例按引用计数随查询释放，没有常驻连接要关；只为与 MySQL 引擎同接口。"""
