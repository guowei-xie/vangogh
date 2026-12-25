"""``tables_svc.run_business_query`` 单测。

admin ``POST /_introspect/duckdb/query`` 的受控只读 SQL 执行层；一旦 read_only 语义
或行数截断逻辑回归，运营在后台跑探查 SQL 就可能误改业务库或拉穿大表内存。
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import duckdb
import pytest

from vangogh.admin.services import tables_svc
from vangogh.common import business_duckdb
from vangogh.common.errors import (
    BackendSqlError,
    BusinessDbUnavailable,
    QueryTimeout,
)


@pytest.fixture
def tmp_business_duckdb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "biz.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("CREATE TABLE main.t_users(id INT, name VARCHAR)")
    con.execute("INSERT INTO main.t_users VALUES (1,'a'),(2,'b'),(3,'c'),(4,'d'),(5,'e')")
    con.close()

    from vangogh.common.config import BusinessDuckdbCfg, get_config

    cfg = get_config()
    monkeypatch.setattr(
        cfg,
        "business_duckdb",
        BusinessDuckdbCfg(
            database=str(db_path),
            allowed_schemas=["main"],
            query_timeout_ms=5000,
            row_limit=3,
        ),
    )
    return db_path


def test_run_query_happy_path(tmp_business_duckdb: Path):
    out = asyncio.run(
        tables_svc.run_business_query("SELECT id, name FROM main.t_users WHERE id <= 2 ORDER BY id")
    )
    assert out["columns"] == ["id", "name"]
    assert out["rows"] == [[1, "a"], [2, "b"]]
    assert out["row_count"] == 2
    assert out["truncated"] is False
    assert out["limit"] == 3  # 复用 fixture 的 row_limit=3
    assert "elapsed_ms" in out


def test_run_query_truncates_at_row_limit(tmp_business_duckdb: Path):
    out = asyncio.run(
        tables_svc.run_business_query("SELECT id FROM main.t_users ORDER BY id")
    )
    assert out["row_count"] == 3
    assert out["truncated"] is True


def test_run_query_caller_limit_clamped_to_row_limit(tmp_business_duckdb: Path):
    """用户传 limit=10 但 row_limit=3，应被截顶到 3。"""
    out = asyncio.run(
        tables_svc.run_business_query("SELECT id FROM main.t_users ORDER BY id", limit=10)
    )
    assert out["limit"] == 3
    assert out["row_count"] == 3
    assert out["truncated"] is True


def test_run_query_read_only_rejects_write(tmp_business_duckdb: Path):
    """read_only 连接应让任何写入直接报 BACKEND_SQL_ERROR——不靠 SQL 文本黑名单。"""
    with pytest.raises(BackendSqlError):
        asyncio.run(
            tables_svc.run_business_query("DELETE FROM main.t_users WHERE id = 1")
        )


def test_run_query_syntax_error_becomes_backend_sql_error(tmp_business_duckdb: Path):
    with pytest.raises(BackendSqlError):
        asyncio.run(tables_svc.run_business_query("SELECT FROM"))


def test_run_query_db_unavailable(monkeypatch: pytest.MonkeyPatch):
    from vangogh.common.config import BusinessDuckdbCfg, get_config

    cfg = get_config()
    monkeypatch.setattr(cfg, "business_duckdb", BusinessDuckdbCfg(database=""))
    with pytest.raises(BusinessDbUnavailable):
        asyncio.run(tables_svc.run_business_query("SELECT 1"))


def test_run_query_timeout(tmp_business_duckdb: Path, monkeypatch: pytest.MonkeyPatch):
    """模拟同步执行卡住，asyncio.wait_for 触发 QueryTimeout。"""
    import time

    def _slow(sql, args, max_rows, cancel=None):
        time.sleep(0.5)
        return [], [], False

    # 把 query_timeout_ms 调到 50ms，再 patch 同步执行慢响应。
    from vangogh.common.config import BusinessDuckdbCfg, get_config

    cfg = get_config()
    monkeypatch.setattr(
        cfg,
        "business_duckdb",
        BusinessDuckdbCfg(
            database=str(tmp_business_duckdb),
            allowed_schemas=["main"],
            query_timeout_ms=50,
            row_limit=10,
        ),
    )
    monkeypatch.setattr(business_duckdb, "_run_select_sync", _slow)

    with pytest.raises(QueryTimeout):
        asyncio.run(tables_svc.run_business_query("SELECT 1"))
