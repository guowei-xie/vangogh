"""单测用的本地业务库替身：内存 SQLite 执行 sql_guard 产出的 MySQL 方言 SQL。

为什么用真引擎而不是纯桩：受限表重写的防护是"禁列根本不在子查询的输出里"，只比对
字符串证明不了引擎真的拿不到它。SQLite 认 MySQL 方言的反引号标识符与 ``LIMIT n``，
足以执行重写后的显式列清单子查询；引擎报错按 MySQL 执行层的口径翻译成 BACKEND_*。
"""
from __future__ import annotations

import re
import sqlite3
from typing import Any

import pytest

from vangogh.common.config import BusinessDbCfg, BusinessMysqlCfg, get_config
from vangogh.common.errors import BackendColumnMissing, BackendSqlError, BackendTableMissing

_RE_NO_COLUMN = re.compile(r"no such column: (\S+)")
_RE_NO_TABLE = re.compile(r"no such table: (\S+)")


def install(
    monkeypatch: pytest.MonkeyPatch,
    setup_sql: list[str],
    *,
    row_limit: int = 100,
    default_limit: int = 50,
) -> sqlite3.Connection:
    """建库并把网关的本地执行函数换成 SQLite 版；返回连接供用例补数据。"""
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    for stmt in setup_sql:
        conn.execute(stmt)

    async def fake_execute_select(sql: str) -> tuple[list[str], list[list[Any]]]:
        try:
            cur = conn.execute(sql)
        except sqlite3.OperationalError as e:
            msg = str(e)
            if m := _RE_NO_COLUMN.search(msg):
                prefix, _, col = m.group(1).rpartition(".")
                raise BackendColumnMissing(col, prefix or None) from e
            if m := _RE_NO_TABLE.search(msg):
                raise BackendTableMissing(m.group(1)) from e
            raise BackendSqlError(msg) from e
        cols = [d[0] for d in (cur.description or [])]
        return cols, [list(r) for r in cur.fetchall()]

    monkeypatch.setattr("vangogh.gateway.query_service.execute_select", fake_execute_select)
    monkeypatch.setattr(get_config(), "business_db", BusinessDbCfg(engine="mysql"))
    monkeypatch.setattr(
        get_config(),
        "business_mysql",
        BusinessMysqlCfg(
            host="sqlite-stub",
            database="biz",
            query_timeout_ms=5000,
            row_limit=row_limit,
            default_limit=default_limit,
        ),
    )
    return conn
