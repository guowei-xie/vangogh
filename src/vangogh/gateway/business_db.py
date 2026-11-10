"""业务侧只读 DuckDB 数据源。

DuckDB 官方 Python 驱动只暴露同步 API。为了不阻塞事件循环，所有查询都
通过 ``asyncio.to_thread`` 丢到默认线程池；每次查询取一个独立 cursor、用完归还
（DuckDB 文档要求每线程一个连接）。连接管理见 ``common/business_duckdb.py``。

异常映射：底层 DuckDB 抛出的异常会被翻译为可枚举的 VangoghError 子类，避免
gateway 顶层 except Exception 把所有失败兜成不透明的 INTERNAL_ERROR。
映射规则见 ``_translate_duckdb_error``。
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any

import duckdb

from vangogh.common.business_duckdb import QueryCancel, business_cursor, run_with_timeout
from vangogh.common.config import get_config
from vangogh.common.errors import (
    BackendColumnMissing,
    BackendSqlError,
    BackendTableMissing,
    BusinessDbUnavailable,
    VangoghError,
    QueryTimeout,
)
from vangogh.common.logging import get_logger

log = get_logger(__name__)

# DuckDB 错误消息正则。CatalogException 文案稳定（"Table with name X does not exist!"），
# BinderException 在列缺失场景为 'Referenced column "X" not found'；二者解析失败时
# 兜回 BackendSqlError，调用方拿到引擎消息片段，不会再看到 INTERNAL_ERROR。
_RE_TABLE_MISSING = re.compile(
    r'Table with name "?([A-Za-z0-9_.]+)"? does not exist'
)
_RE_COLUMN_MISSING = re.compile(r'Referenced column "([^"]+)" not found')
# 列**带表/别名前缀**时 DuckDB 换一种文案：'Values list "s" does not have a column
# named "gmv"'。两种都要认——受限表重写（PRD §7.2.4）把表换成子查询后，`s.gmv` 这类
# 最常见的写法走的正是这一条；漏掉它，禁列会以一句无法归类的 BackendSqlError 冒出来，
# query_service._reclassify_denied_column 也就认不出该翻成 FORBIDDEN_COLUMN。
_RE_COLUMN_MISSING_QUALIFIED = re.compile(
    r'"([^"]+)" does not have a column named "([^"]+)"'
)


def _translate_duckdb_error(exc: BaseException) -> VangoghError:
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


def _execute_select_sync(
    sql: str, cancel: QueryCancel | None = None
) -> tuple[list[str], list[list[Any]]]:
    with business_cursor(cancel) as cur:
        cur.execute(sql)
        cols = [d[0] for d in (cur.description or [])]
        rows = cur.fetchall()
    return cols, [list(r) for r in rows]


async def execute_select(sql: str) -> tuple[list[str], list[list[Any]]]:
    """在线程池里跑同步 DuckDB 查询；超时映射为 QueryTimeout，
    其它 DuckDB 异常通过 ``_translate_duckdb_error`` 映射为可枚举 VangoghError。
    """
    cfg = get_config().business_duckdb
    timeout_s = cfg.query_timeout_ms / 1000
    started = time.monotonic()
    try:
        return await run_with_timeout(_execute_select_sync, sql, timeout_s=timeout_s)
    except asyncio.TimeoutError as e:
        # run_with_timeout 已对 cursor 调 interrupt()，查询线程会尽快结束并归还实例
        log.warning(
            "business_duckdb_query_timeout_interrupted",
            elapsed_s=round(time.monotonic() - started, 1),
            sql_preview=sql[:200].replace("\n", " "),
        )
        raise QueryTimeout() from e
    except VangoghError:
        # business_cursor 已抛出的 VangoghError（未配置 / 打不开）原样冒泡
        raise
    except duckdb.Error as e:
        raise _translate_duckdb_error(e) from e
