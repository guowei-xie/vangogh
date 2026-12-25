"""本地业务库 MySQL 引擎 × 真实 MySQL 8.0。默认跳过。

启用时给一个**可建库的**测试账号，用例自建临时库和只读账号、跑完删除::

    VANGOGH_TEST_MYSQL_DSN=root:<口令>@127.0.0.1:13306 \\
        uv run pytest tests/integration/test_business_mysql_live.py -q

单测用替身驱动证明了控制流，这里证明的是**引擎真实行为**与假设一致：报错文案、
服务端超时中断、只读会话、DECIMAL 归一化、显式列清单裁列，以及 sqlglot mysql 方言
对反斜杠字面量的切分与服务端一致（ACL 防护的前提）。
"""
from __future__ import annotations

import asyncio
import os
import re
import uuid

import pymysql
import pytest

from tests.unit.fake_db import FakeResult, FakeSession
from vangogh.common import business_mysql, business_store
from vangogh.common.config import BusinessDbCfg, BusinessMysqlCfg, get_config
from vangogh.common.errors import (
    BackendColumnMissing,
    BackendSqlError,
    BackendTableMissing,
    QueryTimeout,
)
from vangogh.common.models import TablesMeta
from vangogh.common.sql_guard import RoleACL, validate_sql
from vangogh.gateway.query_service import QueryActor, run_guarded_select

_DSN = os.environ.get("VANGOGH_TEST_MYSQL_DSN")
pytestmark = pytest.mark.skipif(not _DSN, reason="未设置 VANGOGH_TEST_MYSQL_DSN")

T = "dim_channel"


@pytest.fixture(scope="module")
def database():
    m = re.fullmatch(r"([^:]+):(.*)@([^:@]+):(\d+)", _DSN or "")
    assert m, "VANGOGH_TEST_MYSQL_DSN 格式：user:password@host:port"
    user, password, host, port = m[1], m[2], m[3], int(m[4])
    suffix = uuid.uuid4().hex[:8]
    db, ro = f"vangogh_test_{suffix}", f"vg_ro_{suffix}"
    con = pymysql.connect(host=host, port=port, user=user, password=password, autocommit=True)
    try:
        with con.cursor() as cur:
            cur.execute(f"CREATE DATABASE {db} CHARACTER SET utf8mb4")
            cur.execute(f"CREATE USER '{ro}'@'%' IDENTIFIED BY '{suffix}'")
            cur.execute(f"GRANT SELECT ON {db}.* TO '{ro}'@'%'")
            cur.execute(
                f"CREATE TABLE {db}.{T} (id INT NOT NULL, name VARCHAR(32) COMMENT '渠道名',"
                " gmv DECIMAL(12,2), secret INT)"
            )
            cur.execute(
                f"INSERT INTO {db}.{T} VALUES (1,'a',1.50,9),(2,'b',2.50,9),(3,'c',3,9),(4,'d',4,9)"
            )
        yield BusinessMysqlCfg(host=host, port=port, database=db, user=ro, password=suffix)
    finally:
        with con.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS {db}")
            cur.execute(f"DROP USER IF EXISTS '{ro}'@'%'")
        con.close()


@pytest.fixture
def cfg(database, monkeypatch):
    c = database.model_copy()
    monkeypatch.setattr(get_config(), "business_db", BusinessDbCfg(engine="mysql"))
    monkeypatch.setattr(get_config(), "business_mysql", c)
    return c


def _run(coro):
    async def _wrap():
        try:
            return await coro
        finally:
            await business_store.close_pools()

    return asyncio.run(_wrap())


def test_select_and_decimal_normalization(cfg):
    cols, rows, truncated = _run(
        business_store.run_select(f"SELECT count(*) AS n, sum(gmv) AS s, avg(gmv) AS a FROM {T}")
    )
    assert cols == ["n", "s", "a"] and truncated is False
    assert rows == [[4, 11, 2.75]] and isinstance(rows[0][1], int)


def test_session_is_read_only(cfg):
    assert _run(business_store.run_select("SELECT @@transaction_read_only"))[1] == [[1]]
    with pytest.raises(BackendSqlError):
        _run(business_store.run_select(f"DELETE FROM {T}"))


def test_error_translation_matches_engine_messages(cfg):
    with pytest.raises(BackendTableMissing) as e:
        _run(business_store.run_select("SELECT * FROM no_such_table_xyz"))
    assert e.value.details["table"] == "no_such_table_xyz"
    with pytest.raises(BackendColumnMissing) as e:
        _run(business_store.run_select(f"SELECT s.nope FROM {T} s"))
    assert (e.value.details["column"], e.value.details["table"]) == ("nope", "s")
    with pytest.raises(BackendSqlError):
        _run(business_store.run_select("SELECT FROM"))
    with pytest.raises(BackendSqlError):  # DuckDB 方言函数在 MySQL 上不存在
        _run(business_store.run_select("SELECT strftime(now(), '%Y')"))


def test_query_timeout(cfg):
    cfg.query_timeout_ms = 300
    big = " CROSS JOIN ".join(f"information_schema.columns c{i}" for i in range(4))
    with pytest.raises(QueryTimeout):
        _run(business_store.run_select(f"SELECT count(*) FROM {big}"))


def test_stream_truncation(cfg):
    _c, rows, truncated = _run(business_store.run_select(f"SELECT * FROM {T}", max_rows=3))
    assert len(rows) == 3 and truncated is True


def test_list_and_reflect(cfg):
    assert _run(business_store.list_tables()) == [{"name": T, "schema": cfg.database}]
    cols = _run(business_store.reflect_columns([T]))[T]
    assert [c["name"] for c in cols] == ["id", "name", "gmv", "secret"]
    assert cols[1]["cn_name"] == "渠道名" and cols[0]["nullable"] is False


def test_backslash_literal_split_matches_guard(cfg):
    """服务端把 ``'a\\'b'`` 解成 ``a'b``——与 sqlglot mysql 方言一致，守卫看到的就是执行的。"""
    guarded = validate_sql(
        f"SELECT 'a\\'b' AS v FROM {T} LIMIT 1", RoleACL(role_code="r", allowed_tables={T: []})
    )
    assert _run(business_mysql.run_select(guarded.sql))[1] == [["a'b"]]


def test_denied_column_explicit_list_on_engine(cfg):
    """配禁列的角色：SELECT * 被展开为显式列清单，引擎上真的拿不到禁列。"""
    names = ["id", "name", "gmv", "secret"]
    meta = TablesMeta(name=T, schema_name="biz", sensitivity="internal",
                      columns_json=[{"name": n} for n in names])
    out = _run(
        run_guarded_select(
            FakeSession([FakeResult([meta])]),  # type: ignore[arg-type]
            QueryActor(role_code="r"),
            RoleACL(role_code="r", allowed_tables={T: ["!secret"]}),
            f"SELECT * FROM {T} LIMIT 2",
            "run_query",
        )
    )
    assert out["columns"] == names[:-1] and out["row_count"] == 2
