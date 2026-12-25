"""本地业务库执行层单测：错误翻译、值归一化、连接池保护与 admin 探查。

错误翻译是飞轮里"诊断信号"的来源：doctor 靠具体的 error.code 给出"疑似表迁移"等
可执行提示；映射回归的线上现象是裸 INTERNAL_ERROR，调用方完全黑盒。
errno 与文案取自 MySQL 8.0 及兼容引擎实测。

连接池 / 游标用替身驱动：超时兜底要证明三件事——抛 QueryTimeout、对原线程发了
``KILL QUERY``、出事的连接不回池。真实库上的行为由 tests/integration/test_business_mysql_live.py 覆盖。
"""
from __future__ import annotations

import asyncio
import datetime as dt
from decimal import Decimal
from typing import Any

import pymysql
import pytest

from vangogh.admin.services import tables_svc
from vangogh.common import business_mysql
from vangogh.common.business_values import normalize_value
from vangogh.common.config import BusinessDbCfg, BusinessMysqlCfg, get_config
from vangogh.common.errors import (
    BackendColumnMissing,
    BackendSqlError,
    BackendTableMissing,
    BusinessDbUnavailable,
    ForbiddenStmt,
    QueryTimeout,
    TableNotFound,
)

# ---------------- 错误翻译 ----------------


def _op(code: int, msg: str) -> pymysql.err.OperationalError:
    return pymysql.err.OperationalError(code, msg)


def test_translate_table_missing():
    err = business_mysql.translate_mysql_error(
        pymysql.err.ProgrammingError(1146, "Table 'vangogh.no_such_table' doesn't exist")
    )
    assert isinstance(err, BackendTableMissing)
    assert err.details["table"] == "no_such_table"


def test_translate_column_missing():
    err = business_mysql.translate_mysql_error(_op(1054, "Unknown column 'nope' in 'field list'"))
    assert isinstance(err, BackendColumnMissing)
    assert err.details["column"] == "nope"
    assert "table" not in err.details


def test_translate_qualified_column_missing():
    """带别名前缀的列（``s.gmv``）要拆开——query_service 靠 column 回译禁列。"""
    err = business_mysql.translate_mysql_error(_op(1054, "Unknown column 's.gmv' in 'field list'"))
    assert isinstance(err, BackendColumnMissing)
    assert err.details["column"] == "gmv"
    assert err.details["table"] == "s"


@pytest.mark.parametrize(
    "exc",
    [
        _op(7583, "[DuckDB] INTERRUPT Error: Interrupted!."),
        _op(3024, "Query execution was interrupted, maximum statement execution time exceeded"),
    ],
)
def test_translate_server_interrupt_is_timeout(exc):
    assert isinstance(business_mysql.translate_mysql_error(exc), QueryTimeout)


def test_translate_syntax_error_keeps_engine_excerpt():
    err = business_mysql.translate_mysql_error(
        pymysql.err.ProgrammingError(1064, "You have an error in your SQL syntax; near 'FROM x'")
    )
    assert isinstance(err, BackendSqlError)
    assert "near 'FROM x'" in err.details["engine_message_excerpt"]


@pytest.mark.parametrize(
    "exc",
    [
        _op(2003, "Can't connect to MySQL server on 'x'"),
        _op(2013, "Lost connection to MySQL server during query"),
        _op(1045, "Access denied for user 'u'@'h'"),
        ConnectionRefusedError("refused"),
    ],
)
def test_translate_connection_problems_unavailable(exc):
    assert isinstance(business_mysql.translate_mysql_error(exc), BusinessDbUnavailable)


def test_translate_unknown_errno_falls_back_to_sql_error():
    err = business_mysql.translate_mysql_error(_op(1370, "execute command denied ... strftime"))
    assert isinstance(err, BackendSqlError)


# ---------------- 值归一化 ----------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (Decimal("1463"), 1463),
        (Decimal("3.00"), 3),
        (Decimal("0.3333333333333333"), 0.3333333333333333),
        (Decimal(2**60 + 1), 2**60 + 1),  # 大整数不过 float，不丢精度
        (b"\xe4\xb8\xad", "中"),
        (b"\xff", "�"),
        (dt.timedelta(hours=1, minutes=2), "1:02:00"),
        (dt.date(2026, 1, 2), dt.date(2026, 1, 2)),
        ("NA", "NA"),
        (None, None),
    ],
)
def test_normalize_value(raw, expected):
    out = normalize_value(raw)
    assert out == expected
    assert type(out) is type(expected)


# ---------------- 配置缺失 ----------------


def _set_cfg(monkeypatch, **kw: Any) -> BusinessMysqlCfg:
    base = dict(host="h", database="biz", user="u", query_timeout_ms=200, row_limit=5)
    base.update(kw)
    cfg = BusinessMysqlCfg(**base)
    monkeypatch.setattr(get_config(), "business_db", BusinessDbCfg(engine="mysql"))
    monkeypatch.setattr(get_config(), "business_mysql", cfg)
    return cfg


def test_unconfigured_host_is_unavailable(monkeypatch):
    _set_cfg(monkeypatch, host="")
    with pytest.raises(BusinessDbUnavailable, match="未配置"):
        asyncio.run(business_mysql.run_select("SELECT 1"))


def test_missing_password_file_is_unavailable_not_fallback(monkeypatch, tmp_path):
    """口令文件配了但不存在：直接报错，不静默回落明文 password。"""
    _set_cfg(monkeypatch, password="plain", password_file=str(tmp_path / "nope"))
    with pytest.raises(BusinessDbUnavailable, match="口令文件"):
        asyncio.run(business_mysql.run_select("SELECT 1"))


# ---------------- 替身驱动：超时 / 截断 / 连接回收 ----------------


class _FakeCursor:
    def __init__(self, conn: _FakeConn, rows: list[tuple], delay: float, error: Exception | None):
        self.conn, self._rows, self._delay, self._error = conn, rows, delay, error
        self.description = [("a",), ("b",)]
        self.executed: list[str] = []

    async def execute(self, sql, args=None):
        self.executed.append(sql)
        self.conn.pool.executed.append((self.conn.tid, sql))
        if sql.startswith("KILL QUERY"):
            return
        if self._error:
            raise self._error
        await asyncio.sleep(self._delay)

    async def fetchall(self):
        return self._rows

    async def fetchmany(self, n):
        return self._rows[:n]

    async def close(self):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        pass


class _FakeConn:
    def __init__(self, pool: _FakePool, tid: int):
        self.pool, self.tid, self.closed = pool, tid, False

    def thread_id(self):
        return self.tid

    def cursor(self, *_cls):
        cur = _FakeCursor(self, self.pool.rows, self.pool.delay, self.pool.error)

        class _Awaitable:
            def __await__(self):
                async def _c():
                    return cur

                return _c().__await__()

            async def __aenter__(self):
                return cur

            async def __aexit__(self, *a):
                pass

        return _Awaitable()

    def close(self):
        self.closed = True


class _FakePool:
    def __init__(self, rows=None, delay=0.0, error=None):
        self.rows = rows or [(Decimal("1.5"), b"x")]
        self.delay, self.error = delay, error
        self._closed = False
        self.executed: list[tuple[int, str]] = []
        self.released: list[_FakeConn] = []
        self._next = 100

    async def acquire(self):
        self._next += 1
        return _FakeConn(self, self._next)  # 每次取到新连接：KILL 走的是另一条

    def release(self, conn):
        self.released.append(conn)


@pytest.fixture
def fake_pool(monkeypatch):
    def _install(**kw):
        pool = _FakePool(**kw)

        async def _get_pool(_cfg):
            return pool

        monkeypatch.setattr(business_mysql, "_get_pool", _get_pool)
        return pool

    return _install


def test_run_select_normalizes_and_reuses_connection(monkeypatch, fake_pool):
    _set_cfg(monkeypatch)
    pool = fake_pool()
    cols, rows, truncated = asyncio.run(business_mysql.run_select("SELECT a, b FROM t"))
    assert cols == ["a", "b"] and rows == [[1.5, "x"]] and truncated is False
    (conn,) = pool.released
    assert conn.closed is False  # 正常结束的连接回池复用


def test_client_side_timeout_kills_and_discards(monkeypatch, fake_pool):
    _set_cfg(monkeypatch, query_timeout_ms=50)
    monkeypatch.setattr(business_mysql, "_CLIENT_GRACE_S", 0.05)
    pool = fake_pool(delay=5)
    with pytest.raises(QueryTimeout):
        asyncio.run(business_mysql.run_select("SELECT slow FROM t"))
    victim = next(c for c in pool.released if c.tid == 101)
    assert victim.closed is True  # 出事的连接丢弃
    assert (102, "KILL QUERY 101") in pool.executed  # 另取连接 KILL 原线程


def test_statement_error_keeps_connection_but_connection_error_discards(monkeypatch, fake_pool):
    _set_cfg(monkeypatch)
    pool = fake_pool(error=_op(1054, "Unknown column 'x' in 'field list'"))
    with pytest.raises(BackendColumnMissing):
        asyncio.run(business_mysql.run_select("SELECT x FROM t"))
    assert pool.released[-1].closed is False

    pool = fake_pool(error=_op(2013, "Lost connection to MySQL server during query"))
    with pytest.raises(BusinessDbUnavailable):
        asyncio.run(business_mysql.run_select("SELECT 1"))
    assert pool.released[-1].closed is True


def test_truncated_stream_discards_connection(monkeypatch, fake_pool):
    """流式游标截断后还压着未读结果，连接不能回池。"""
    _set_cfg(monkeypatch)
    pool = fake_pool(rows=[(i, i) for i in range(10)])
    _cols, rows, truncated = asyncio.run(business_mysql.run_select("SELECT a, b FROM t", max_rows=3))
    assert truncated is True and len(rows) == 3
    assert pool.released[-1].closed is True


# ---------------- admin 探查 ----------------


def test_run_business_query_clamps_limit(monkeypatch):
    _set_cfg(monkeypatch, row_limit=5)
    seen: dict[str, Any] = {}

    async def fake_run_select(sql, args=None, *, max_rows=None, discard_conn=False):
        seen["max_rows"] = max_rows
        seen["discard_conn"] = discard_conn
        return ["a"], [[1]], True

    monkeypatch.setattr(business_mysql, "run_select", fake_run_select)
    out = asyncio.run(tables_svc.run_business_query("SELECT a FROM t", limit=999))
    assert seen["max_rows"] == 5
    assert seen["discard_conn"] is True  # 临时查询的连接不回池
    assert out["limit"] == 5 and out["truncated"] is True and out["rows"] == [[1]]

    asyncio.run(tables_svc.run_business_query("SELECT a FROM t"))
    assert seen["max_rows"] == 5  # 不传 limit 用 row_limit


def test_list_and_introspect_business_tables(monkeypatch):
    _set_cfg(monkeypatch)

    async def fake_list(db=None):
        return [{"name": "t1", "schema": "biz"}, {"name": "t2", "schema": "biz"}]

    async def fake_reflect(tables):
        return {"t1": [{"name": "a", "type": "varchar", "cn_name": "甲", "semantic": "",
                        "masked": False, "nullable": True}]}

    monkeypatch.setattr(business_mysql, "list_tables", fake_list)
    monkeypatch.setattr(business_mysql, "reflect_columns", fake_reflect)
    assert asyncio.run(tables_svc.list_business_tables()) == [
        {"name": "t1", "schema": "biz"},
        {"name": "t2", "schema": "biz"},
    ]
    out = asyncio.run(tables_svc.introspect_business_table("t1"))
    assert out["source"] == "local" and out["columns"][0]["cn_name"] == "甲"
    with pytest.raises(TableNotFound):
        asyncio.run(tables_svc.introspect_business_table("t9"))


@pytest.mark.parametrize(
    "sql", ["SELECT 1; SET SESSION transaction_read_only=0", "SET @a=1; SELECT @a"]
)
def test_run_business_query_rejects_multi_statement(monkeypatch, sql):
    """aiomysql 强制开启多语句，admin 通道先在词法层拒掉。"""
    _set_cfg(monkeypatch)

    async def boom(*a, **k):
        raise AssertionError("不应执行")

    monkeypatch.setattr(business_mysql, "run_select", boom)
    with pytest.raises(ForbiddenStmt):
        asyncio.run(tables_svc.run_business_query(sql))


def test_discard_conn_closes_even_on_success(monkeypatch, fake_pool):
    _set_cfg(monkeypatch)
    pool = fake_pool()
    asyncio.run(business_mysql.run_select("SET SESSION sql_mode=''", discard_conn=True))
    assert pool.released[-1].closed is True
