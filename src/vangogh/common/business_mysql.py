"""业务侧只读数据源（MySQL 引擎）的连接与执行。

对外是 MySQL 协议与方言（实测：``::`` / strftime / regexp_matches / GROUP BY ALL /
``* EXCLUDE`` 均不可用），所以 sql_guard 对本地业务库一律按 ``mysql`` 方言解析与
生成 SQL——见 :data:`vangogh.common.sql_guard.BUSINESS_DIALECT`。

写保护三道
----------
1. 账号：网关只配只读账号（仅 SELECT 权限）；
2. 连接：每条连接建立时 ``SET SESSION transaction_read_only=1``；
3. 网关 sql_guard 的语句 / 函数黑名单（admin 临时查询不过 guard，靠前两道；
   它只许单条语句，且连接用完即关，避免会话级 SET 留在池里）。

sql_mode 保持实例默认（反斜杠是字符串转义符、双引号是字符串）。**不要**在会话里
开 ``NO_BACKSLASH_ESCAPES`` / ``ANSI_QUOTES``：sqlglot 的 mysql 方言按默认语义词法
分析，服务端语义一旦与之不同，``'a\\''`` 之类的字面量就会被两边切成不同的 token，
越过表 ACL。

超时
----
服务端会话变量 ``max_execution_time`` 是主机制（部分云厂商的分析引擎会以 7583
``INTERRUPT`` 中断查询）；客户端 ``asyncio.wait_for`` 只是兜底：等待超过
``timeout + 宽限`` 仍无结果时，另取一条连接 ``KILL QUERY`` 掉它，并丢弃这条连接。
"""
from __future__ import annotations

import asyncio
import re
from typing import Any

import aiomysql
import pymysql

from vangogh.common.business_values import normalize_rows
from vangogh.common.config import BusinessMysqlCfg, get_config
from vangogh.common.errors import (
    BackendColumnMissing,
    BackendSqlError,
    BackendTableMissing,
    BusinessDbUnavailable,
    QueryTimeout,
    VangoghError,
    engine_excerpt,
)
from vangogh.common.logging import get_logger

log = get_logger(__name__)

# 客户端兜底等待 = 服务端超时 + 宽限；服务端先中断，语义更准的 QUERY_TIMEOUT 先到
_CLIENT_GRACE_S = 5.0

# 服务端已中断查询（max_execution_time 到期 / 被 KILL QUERY）
_TIMEOUT_ERRNOS = frozenset({3024, 7583})
# 连接层问题：连不上 / 断开 / 认证 / 库权限 / 连接数打满
_UNAVAILABLE_ERRNOS = frozenset({1040, 1044, 1045, 1049, 1203, 2002, 2003, 2005, 2006, 2013, 2055})

_RE_TABLE_MISSING = re.compile(r"Table '([^']+)' doesn't exist")
_RE_COLUMN_MISSING = re.compile(r"Unknown column '([^']+)'")

_pools: dict[int, aiomysql.Pool] = {}


def _errno(exc: BaseException) -> int | None:
    args = getattr(exc, "args", ())
    return args[0] if args and isinstance(args[0], int) else None


def _errmsg(exc: BaseException) -> str:
    args = getattr(exc, "args", ())
    if len(args) > 1 and isinstance(args[1], str):
        return args[1]
    return str(exc)


def translate_mysql_error(exc: BaseException) -> VangoghError:
    """把 MySQL 驱动异常翻译为可枚举的 VangoghError。

    - 1146 ``Table 'db.t' doesn't exist``      → BackendTableMissing(t)
    - 1054 ``Unknown column 's.col' in ...``   → BackendColumnMissing(col, s)
    - 3024 / 7583（服务端中断）                → QueryTimeout
    - 连接类 errno / OSError                   → BusinessDbUnavailable
    - 其余                                     → BackendSqlError（带引擎原文摘录）
    """
    if isinstance(exc, VangoghError):
        return exc
    code = _errno(exc)
    msg = _errmsg(exc)
    if code == 1146:
        m = _RE_TABLE_MISSING.search(msg)
        if m:
            return BackendTableMissing(m.group(1).rsplit(".", 1)[-1])
    if code == 1054:
        m = _RE_COLUMN_MISSING.search(msg)
        if m:
            prefix, _, col = m.group(1).rpartition(".")
            return BackendColumnMissing(col, prefix or None)
    if code in _TIMEOUT_ERRNOS or "INTERRUPT Error" in msg:
        return QueryTimeout()
    if code in _UNAVAILABLE_ERRNOS or isinstance(exc, OSError):
        return BusinessDbUnavailable(f"业务库不可用: {engine_excerpt(msg) or type(exc).__name__}")
    return BackendSqlError(msg)


def _cfg() -> BusinessMysqlCfg:
    return get_config().business_mysql


async def _get_pool(cfg: BusinessMysqlCfg) -> aiomysql.Pool:
    """当前事件循环的连接池（惰性创建；池绑定事件循环，故按 loop 分别缓存）。"""
    key = id(asyncio.get_running_loop())
    pool = _pools.get(key)
    if pool is not None and not pool._closed:  # noqa: SLF001 - aiomysql 无公开属性
        return pool
    if not cfg.host or not cfg.database:
        raise BusinessDbUnavailable(
            "business_mysql.host / database 未配置；请在 config.ini [business_mysql] 段填写"
        )
    try:
        password = cfg.resolve_password()
    except FileNotFoundError as e:
        raise BusinessDbUnavailable(f"业务库口令文件不存在: {e}") from e
    init_command = (
        "SET SESSION transaction_read_only=1, "
        f"max_execution_time={max(0, int(cfg.query_timeout_ms))}"
    )
    try:
        new = await aiomysql.create_pool(
            host=cfg.host,
            port=cfg.port,
            user=cfg.user,
            password=password,
            db=cfg.database,
            charset="utf8mb4",
            autocommit=True,
            minsize=0,
            maxsize=max(1, cfg.pool_max),
            connect_timeout=cfg.connect_timeout_sec,
            init_command=init_command,
            pool_recycle=600,
        )
    except (pymysql.err.MySQLError, OSError) as e:
        raise translate_mysql_error(e) from e
    pool = _pools.setdefault(key, new)
    if pool is not new:
        new.close()
    return pool


async def close_pools() -> None:
    """进程退出时关闭全部连接池（gateway / admin 的 lifespan 调用）。"""
    pools = list(_pools.values())
    _pools.clear()
    for p in pools:
        p.close()
        try:
            await p.wait_closed()
        except Exception:  # noqa: BLE001 - 退出路径尽力而为
            pass


async def _kill_query(pool: aiomysql.Pool, thread_id: int | None) -> None:
    if not thread_id:
        return
    try:
        conn = await asyncio.wait_for(pool.acquire(), timeout=3)
    except Exception:  # noqa: BLE001
        return
    try:
        async with conn.cursor() as cur:
            await asyncio.wait_for(cur.execute(f"KILL QUERY {int(thread_id)}"), timeout=3)
    except Exception:  # noqa: BLE001 - 查询可能已自行结束
        pass
    finally:
        pool.release(conn)


async def run_select(
    sql: str,
    args: tuple[Any, ...] | list[Any] | None = None,
    *,
    max_rows: int | None = None,
    discard_conn: bool = False,
) -> tuple[list[str], list[list[Any]], bool]:
    """执行一条只读 SQL，返回 ``(columns, rows, truncated)``。

    ``max_rows`` 为 None 时全量取回（网关链路的 SQL 已由 sql_guard 注入 LIMIT）；
    给定时用流式游标只取 ``max_rows + 1`` 行判断截断，截断后丢弃连接（不读完剩余结果）
    ——admin 临时查询不改写用户 SQL，靠这一条防止大结果集撑爆内存。

    ``discard_conn=True``：用完即关、不回池。admin 临时查询不过 sql_guard，
    ``SET SESSION ...`` 之类的会话改动若留在池化连接上，会被之后的网关查询沿用。
    """
    cfg = _cfg()
    pool = await _get_pool(cfg)
    try:
        conn = await asyncio.wait_for(pool.acquire(), timeout=cfg.connect_timeout_sec + 1)
    except TimeoutError as e:
        raise BusinessDbUnavailable("业务库连接池取连接超时（连接数打满或网络不可达）") from e
    except (pymysql.err.MySQLError, OSError) as e:
        raise translate_mysql_error(e) from e

    reusable = False
    thread_id = conn.thread_id()
    wait_s = max(0, cfg.query_timeout_ms) / 1000 + _CLIENT_GRACE_S
    try:
        cursor_cls = aiomysql.SSCursor if max_rows is not None else aiomysql.Cursor
        cur = await conn.cursor(cursor_cls)

        async def _work() -> tuple[list[str], list[Any], bool]:
            await cur.execute(sql, args)
            cols = [d[0] for d in (cur.description or [])]
            if max_rows is None:
                fetched = list(await cur.fetchall())
                return cols, fetched, False
            fetched = list(await cur.fetchmany(max_rows + 1))
            return cols, fetched[:max_rows], len(fetched) > max_rows

        try:
            cols, raw_rows, truncated = await asyncio.wait_for(_work(), timeout=wait_s)
        except TimeoutError as e:
            log.warning(
                "business_mysql_query_timeout_killed",
                wait_s=wait_s,
                sql_preview=sql[:200].replace("\n", " "),
            )
            await _kill_query(pool, thread_id)
            raise QueryTimeout() from e
        except asyncio.CancelledError:
            # 客户端已断开或取消了这次调用（见 gateway/cancellation）：别让查询在业务库上
            # 白跑到超时。连接不回池（reusable 仍为 False）。
            log.info("business_mysql_query_cancelled_killed", sql_preview=sql[:200].replace("\n", " "))
            await _kill_query(pool, thread_id)
            raise
        except (pymysql.err.MySQLError, OSError) as e:
            err = translate_mysql_error(e)
            # 语句级错误后连接仍健康，可回池；连接级错误与中断一律丢弃
            reusable = not discard_conn and isinstance(
                err, (BackendSqlError, BackendTableMissing, BackendColumnMissing)
            )
            raise err from e
        if not truncated:  # 截断时流式游标里还压着未读完的结果，不能回池
            await cur.close()
            reusable = not discard_conn
        rows = normalize_rows(raw_rows)
        return cols, rows, truncated
    finally:
        if not reusable:
            conn.close()
        pool.release(conn)


async def list_tables() -> list[dict[str, str]]:
    """``[business_mysql] database`` 这一个库内的全部基表，按表名升序；不跨库枚举。"""
    _cols, rows, _t = await run_select(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = %s AND table_type = 'BASE TABLE' ORDER BY table_name",
        (_cfg().database,),
    )
    return [{"name": r[0], "schema": _cfg().database} for r in rows]


async def reflect_columns(tables: list[str]) -> dict[str, list[dict[str, Any]]]:
    """按表反射列定义（columns_json 兼容形态）；``COLUMN_COMMENT`` 预填 ``cn_name``。"""
    if not tables:
        return {}
    db = _cfg().database
    placeholders = ",".join(["%s"] * len(tables))
    _cols, rows, _t = await run_select(
        "SELECT table_name, column_name, data_type, is_nullable, column_comment "
        "FROM information_schema.columns "
        f"WHERE table_schema = %s AND table_name IN ({placeholders}) "
        "ORDER BY table_name, ordinal_position",
        (db, *tables),
    )
    out: dict[str, list[dict[str, Any]]] = {}
    for tbl, cname, ctype, nullable, comment in rows:
        out.setdefault(tbl, []).append(
            {
                "name": cname,
                "type": ctype,
                "cn_name": (comment or "").strip(),
                "semantic": "",
                "masked": False,
                "nullable": str(nullable).upper() == "YES",
            }
        )
    return out
