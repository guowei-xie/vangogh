"""Backend (DuckDB) 异常 → VangoghError 映射的单元测试。

这层映射是飞轮里"诊断信号"的来源：doctor 的"数据源连通性"分支依靠
具体的 error.code 才能给出"疑似表迁移"等可执行提示。映射回归一旦发生，
线上现象就是裸 INTERNAL_ERROR + trace_id，调用方完全黑盒。
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import duckdb
import pytest

from vangogh.common.errors import (
    BackendColumnMissing,
    BackendSqlError,
    BackendTableMissing,
    BusinessDbUnavailable,
    VangoghError,
)
from vangogh.gateway import business_db
from vangogh.gateway.business_db import _translate_duckdb_error, execute_select


@pytest.fixture
def tmp_duckdb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """提供一个最小的 duckdb 文件 + 一张测试表，并把 config 指过去。"""
    db_path = tmp_path / "test.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("CREATE TABLE t(a INT, b INT)")
    con.execute("INSERT INTO t VALUES (1, 2), (3, 4)")
    con.close()

    # 替换 get_config 返回值的 business_duckdb 字段（不动其它配置）。
    from vangogh.common.config import (
        BusinessDuckdbCfg,
        get_config,
    )
    cfg = get_config()
    monkeypatch.setattr(
        cfg,
        "business_duckdb",
        BusinessDuckdbCfg(
            database=str(db_path),
            query_timeout_ms=5000,
            default_limit=100,
            row_limit=1000,
        ),
    )
    return db_path


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_translate_table_missing():
    exc = duckdb.CatalogException("Catalog Error: Table with name nope does not exist!")
    err = _translate_duckdb_error(exc)
    assert isinstance(err, BackendTableMissing)
    assert err.code == "BACKEND_TABLE_MISSING"
    assert err.http_status == 404
    details = err.to_dict()["details"]
    assert details["table"] == "nope"
    # hint / fix_command 是 S9 加的"结构化处置建议"，调用方应该能直接拿到
    assert "hint" in details and details["hint"]
    assert details.get("fix_command") == "/vangogh:doctor"


def test_translate_column_missing():
    exc = duckdb.BinderException(
        'Binder Error: Referenced column "zzz" not found in FROM clause!'
    )
    err = _translate_duckdb_error(exc)
    assert isinstance(err, BackendColumnMissing)
    assert err.code == "BACKEND_COLUMN_MISSING"
    details = err.to_dict()["details"]
    assert details["column"] == "zzz"
    assert "hint" in details and details["hint"]
    assert details.get("fix_command") == "/vangogh:doctor"


def test_translate_qualified_column_missing():
    """列**带表/别名前缀**时 DuckDB 换一种文案，同样要翻成 BACKEND_COLUMN_MISSING。

    受限表重写（PRD §7.2.4）把表换成子查询后，`s.gmv` 这类最常见的写法命中的正是
    这条文案。漏掉它，被禁的列会以一句无法归类的 BackendSqlError 冒出来，
    query_service._reclassify_denied_column 也就没法把它翻回 FORBIDDEN_COLUMN。
    """
    exc = duckdb.BinderException(
        'Binder Error: Values list "s" does not have a column named "gmv"'
    )
    err = _translate_duckdb_error(exc)
    assert isinstance(err, BackendColumnMissing)
    details = err.to_dict()["details"]
    assert details["column"] == "gmv"
    assert details["table"] == "s"


def test_translate_parser_error():
    exc = duckdb.ParserException("Parser Error: syntax error at or near \"SELEC\"")
    err = _translate_duckdb_error(exc)
    assert isinstance(err, BackendSqlError)
    assert err.code == "BACKEND_SQL_ERROR"
    details = err.to_dict()["details"]
    assert "Parser Error" in details["engine_message_excerpt"]
    assert len(details["engine_message_excerpt"]) <= 200
    assert "hint" in details and details["hint"]


def test_translate_binder_other_falls_back_to_sql_error():
    # 不带 "Referenced column" 文本的 BinderException → BackendSqlError 兜底。
    exc = duckdb.BinderException("Binder Error: some other binder issue")
    err = _translate_duckdb_error(exc)
    assert isinstance(err, BackendSqlError)


def test_translate_connection_error_unavailable():
    exc = duckdb.ConnectionException("Connection Error: cannot reach backend")
    err = _translate_duckdb_error(exc)
    assert isinstance(err, BusinessDbUnavailable)
    assert err.http_status == 503
    details = err.to_dict()["details"]
    assert "hint" in details and details["hint"]
    assert details.get("fix_command") == "/vangogh:doctor"


def test_query_timeout_has_hint():
    from vangogh.common.errors import QueryTimeout
    details = QueryTimeout().to_dict()["details"]
    assert "hint" in details and details["hint"]


def test_execute_select_table_missing(tmp_duckdb: Path):
    """端到端：execute_select 应把 duckdb 的 catalog 错误升成 BackendTableMissing。"""
    with pytest.raises(BackendTableMissing) as ei:
        _run(execute_select("SELECT * FROM not_a_table LIMIT 1"))
    assert ei.value.to_dict()["details"]["table"] == "not_a_table"


def test_execute_select_column_missing(tmp_duckdb: Path):
    with pytest.raises(BackendColumnMissing) as ei:
        _run(execute_select("SELECT zzz FROM t LIMIT 1"))
    assert ei.value.to_dict()["details"]["column"] == "zzz"


def test_execute_select_parser_error(tmp_duckdb: Path):
    with pytest.raises(BackendSqlError):
        _run(execute_select("SELEC * FROM t"))


def test_execute_select_happy_path(tmp_duckdb: Path):
    cols, rows = _run(execute_select("SELECT a, b FROM t ORDER BY a"))
    assert cols == ["a", "b"]
    assert rows == [[1, 2], [3, 4]]


def test_internal_error_no_longer_leaks_for_known_failures(tmp_duckdb: Path):
    """回归保险：所有"已识别"的 DuckDB 失败都不应再抛出 InternalError，
    也不应让顶层 except Exception 吞成 INTERNAL_ERROR。"""
    for sql in [
        "SELECT * FROM ghost_table",
        "SELECT nope FROM t",
        "SELEC * FROM t",
    ]:
        with pytest.raises(VangoghError) as ei:
            _run(execute_select(sql))
        assert ei.value.code != "INTERNAL_ERROR"
