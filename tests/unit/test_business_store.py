"""业务库双引擎：分派、方言随引擎、DuckDB 下的完整取数管道、取消中断。"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

import duckdb
import pytest

from tests.unit.fake_db import FakeResult, FakeSession
from vangogh.common import business_duckdb, business_mysql, business_store
from vangogh.common.config import BusinessDbCfg, BusinessDuckdbCfg, get_config
from vangogh.common.errors import ForbiddenColumn, ForbiddenStmt
from vangogh.common.models import TablesMeta
from vangogh.common.sql_guard import RoleACL
from vangogh.gateway.query_service import QueryActor, dialect_for_source, run_guarded_select

ACL = RoleACL(role_code="r", allowed_tables={"t": ["!secret"]})
META = TablesMeta(
    name="t",
    schema_name="main",
    sensitivity="internal",
    columns_json=[{"name": n} for n in ("id", "amt", "secret")],
)


@pytest.fixture
def biz(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "biz.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE t(id INT, amt DECIMAL(10,2), secret INT)")
    con.execute("INSERT INTO t VALUES (1, 1.5, 9), (2, 2.5, 9)")
    con.close()
    monkeypatch.setattr(get_config(), "business_db", BusinessDbCfg())
    monkeypatch.setattr(get_config(), "business_duckdb", BusinessDuckdbCfg(database=str(path)))
    return path


def _query(sql: str):
    return asyncio.run(
        run_guarded_select(
            FakeSession([FakeResult([META])]),  # type: ignore[arg-type]
            QueryActor(role_code="r"),
            ACL,
            sql,
            "run_query",
        )
    )


@pytest.mark.parametrize(("engine", "module"), [("duckdb", business_duckdb), ("mysql", business_mysql)])
def test_dispatch_follows_engine(monkeypatch, engine, module):
    monkeypatch.setattr(get_config(), "business_db", BusinessDbCfg(engine=engine))
    seen = {}

    async def fake(sql, args=None, *, max_rows=None, discard_conn=False):
        seen.update(sql=sql, max_rows=max_rows, discard_conn=discard_conn)
        return ["a"], [[1]], False

    monkeypatch.setattr(module, "run_select", fake)
    assert asyncio.run(business_store.run_select("SELECT 1", max_rows=3, discard_conn=True))[1] == [[1]]
    assert seen == {"sql": "SELECT 1", "max_rows": 3, "discard_conn": True}
    assert business_store.dialect() == dialect_for_source(None) == engine


def test_duckdb_pipeline_uses_duckdb_dialect(biz: Path):
    """双引号是列名、DuckDB 函数可用、DECIMAL 归一化成数值。"""
    out = _query('SELECT "id", amt::DOUBLE AS d FROM t ORDER BY "id"')
    assert out["rows"] == [[1, 1.5], [2, 2.5]]
    total = _query("SELECT sum(amt) AS s FROM t")["rows"][0][0]
    assert total == 4 and isinstance(total, int)


def test_duckdb_pipeline_enforces_denied_columns(biz: Path):
    assert _query("SELECT * FROM t")["columns"] == ["id", "amt"]
    with pytest.raises(ForbiddenColumn):
        _query("SELECT x.secret FROM (SELECT * FROM t) x")


def test_admin_query_rejects_multi_statement_on_duckdb(biz: Path):
    from vangogh.admin.services import tables_svc

    with pytest.raises(ForbiddenStmt):
        asyncio.run(tables_svc.run_business_query("SELECT 1; SELECT 2"))


def test_cancel_interrupts_duckdb_query(biz: Path):
    """客户端断开时查询被中断、实例归还，不会白跑到超时。"""

    async def _go() -> None:
        task = asyncio.create_task(
            business_store.run_select("SELECT count(*) FROM range(100000000000) a")
        )
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_go())
    deadline = time.monotonic() + 5
    while str(biz) in business_duckdb._current and time.monotonic() < deadline:
        time.sleep(0.02)
    assert str(biz) not in business_duckdb._current
