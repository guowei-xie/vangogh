"""run_guarded_select 的数据源路由：本地/远程分派、跨源拒绝、source_meta 透传。

守护点：source_code 为 NULL / 未登记的表走本地（既有行为零变化）；同一非空
source 的查询整体转发远程执行器；混合引用 fail-fast；远程结果照常脱敏；
LIMIT 三元组按"applied 取本地、truncated 取或、effective 取小"合并；审计
details 带远端可追溯锚点。
"""
from __future__ import annotations

import asyncio

import pytest

from tests.unit import sqlite_business_db
from tests.unit.fake_db import FakeResult, FakeSession
from vangogh.common.errors import CrossSourceJoin, TableArchived
from vangogh.common.models import AuditLog, TablesMeta
from vangogh.common.sql_guard import RoleACL
from vangogh.gateway import query_service
from vangogh.gateway.query_service import (
    QueryActor,
    describe_table_for_acl,
    list_tables_for_acl,
    run_guarded_select,
)
from vangogh.gateway.remote_source import RemoteResult


def _meta_row(
    name: str,
    columns: list[dict] | list[str],
    source_code: str | None = None,
    sensitivity: str = "internal",
) -> TablesMeta:
    cols = [{"name": c} if isinstance(c, str) else c for c in columns]
    return TablesMeta(
        name=name,
        schema_name=None,
        sensitivity=sensitivity,
        columns_json=cols,
        source_code=source_code,
    )


_ACTOR = QueryActor(token_hash="th" * 32, role_pack_id=5, role_code="ecom-ops")


def _remote_result(**overrides) -> RemoteResult:
    base = dict(
        columns=["order_no", "cost_total"],
        rows=[["o1", "12.3400"], ["o2", "5.0000"]],
        remote_elapsed_ms=42,
        auto_limit_truncated=False,
        effective_limit=500,
        meta={
            "as_of": "2026-09-01T02:00:00",
            "run_id": 9,
            "stale_months": ["2026-08"],
            "caveats": ["2026-08 尚未进底表"],
        },
        request_id="req-77",
    )
    base.update(overrides)
    return RemoteResult(**base)


def _capture_remote(monkeypatch, result: RemoteResult):
    calls: list[tuple[str, str]] = []

    async def fake_remote(source_code: str, sql: str) -> RemoteResult:
        calls.append((source_code, sql))
        return result

    monkeypatch.setattr(query_service, "execute_remote_select", fake_remote)
    return calls


def _fail_local(monkeypatch):
    async def boom(sql: str):
        raise AssertionError("远程查询不应触达本地业务库")

    monkeypatch.setattr(query_service, "execute_select", boom)


_REMOTE_ACL = RoleACL(
    role_code="ecom-ops",
    allowed_tables={"fact_order_cost": ["*"], "t_local": ["*"]},
    row_filters={},
)


def test_remote_table_routes_to_remote_executor(monkeypatch):
    calls = _capture_remote(monkeypatch, _remote_result())
    _fail_local(monkeypatch)
    session = FakeSession(
        [FakeResult([_meta_row("fact_order_cost", ["order_no", "cost_total"], "example")])]
    )
    out = asyncio.run(
        run_guarded_select(
            session,  # type: ignore[arg-type]
            _ACTOR,
            _REMOTE_ACL,
            "SELECT order_no, cost_total FROM fact_order_cost",
            "run_query",
        )
    )
    (call,) = calls
    assert call[0] == "example"
    assert "LIMIT" in call[1]  # 本地注入的 LIMIT 随 SQL 一起转发
    assert out["columns"] == ["order_no", "cost_total"]
    assert out["row_count"] == 2
    # source_meta 透传
    sm = out["source_meta"]
    assert sm["source"] == "example"
    assert sm["stale_months"] == ["2026-08"]
    assert sm["caveats"] == ["2026-08 尚未进底表"]
    assert sm["request_id"] == "req-77"
    assert sm["remote_elapsed_ms"] == 42
    # LIMIT 合并：applied 取本地（默认注入 → True）；effective 取两侧更小者
    assert out["auto_limit_applied"] is True
    assert out["effective_limit"] == 500  # min(本地 1000, 远端 500)
    # 审计带远端锚点
    (audit,) = [r for r in session.added if isinstance(r, AuditLog)]
    assert audit.ok == 1
    ds = audit.details["data_source"]
    assert ds["source_code"] == "example"
    assert ds["remote_request_id"] == "req-77"
    assert ds["stale_months"] == ["2026-08"]


def test_remote_duckdb_double_quoted_identifiers_not_refused(monkeypatch):
    """远程 DuckDB 源的双引号是标识符；选源前按 MySQL 宽松取表名时不能把它当成本地 SQL 拦掉。

    回归：本地业务库的双引号拒绝曾放在共用解析入口，导致 远程源的 ``"col"`` 写法全被拒。
    """
    calls = _capture_remote(monkeypatch, _remote_result())
    _fail_local(monkeypatch)
    session = FakeSession(
        [FakeResult([_meta_row("fact_order_cost", ["order_no", "cost_total"], "example")])]
    )
    asyncio.run(
        run_guarded_select(
            session,  # type: ignore[arg-type]
            _ACTOR,
            _REMOTE_ACL,
            'SELECT "order_no", "cost_total" FROM fact_order_cost ORDER BY "order_no"',
            "run_query",
        )
    )
    (call,) = calls
    assert call[0] == "example"
    assert '"order_no"' in call[1]


def test_remote_truncated_flag_merged(monkeypatch):
    _capture_remote(
        monkeypatch, _remote_result(auto_limit_truncated=True, effective_limit=10000)
    )
    _fail_local(monkeypatch)
    session = FakeSession(
        [FakeResult([_meta_row("fact_order_cost", ["order_no"], "example")])]
    )
    out = asyncio.run(
        run_guarded_select(
            session,  # type: ignore[arg-type]
            _ACTOR,
            _REMOTE_ACL,
            "SELECT order_no FROM fact_order_cost LIMIT 50",
            "run_query",
        )
    )
    assert out["auto_limit_truncated"] is True  # 任一侧截断都算
    assert out["effective_limit"] == 50  # min(本地 50, 远端 10000)


def test_cross_source_join_rejected(monkeypatch):
    _capture_remote(monkeypatch, _remote_result())
    _fail_local(monkeypatch)
    session = FakeSession(
        [
            FakeResult(
                [
                    _meta_row("fact_order_cost", ["order_no"], "example"),
                    _meta_row("t_local", ["id"], None),
                ]
            )
        ]
    )
    with pytest.raises(CrossSourceJoin) as ei:
        asyncio.run(
            run_guarded_select(
                session,  # type: ignore[arg-type]
                _ACTOR,
                _REMOTE_ACL,
                "SELECT a.order_no FROM fact_order_cost a JOIN t_local b ON a.order_no = b.id",
                "run_query",
            )
        )
    assert set(ei.value.details["sources"]) == {"example", "local"}
    # 失败路径审计照写
    (audit,) = [r for r in session.added if isinstance(r, AuditLog)]
    assert audit.ok == 0
    assert audit.err_code == "CROSS_SOURCE_JOIN"


def test_self_join_same_remote_table_dedup(monkeypatch):
    calls = _capture_remote(monkeypatch, _remote_result())
    _fail_local(monkeypatch)
    session = FakeSession(
        [FakeResult([_meta_row("fact_order_cost", ["order_no", "cost_total"], "example")])]
    )
    out = asyncio.run(
        run_guarded_select(
            session,  # type: ignore[arg-type]
            _ACTOR,
            _REMOTE_ACL,
            "SELECT a.order_no FROM fact_order_cost a "
            "JOIN fact_order_cost b ON a.order_no = b.order_no",
            "run_query",
        )
    )
    assert len(calls) == 1  # 同表多次引用不算跨源，也只转发一次
    assert out["source_meta"]["source"] == "example"


def test_unregistered_table_stays_local(monkeypatch):
    """不在 TablesMeta 的表按既有行为走本地（ACL 已挡未授权表）。"""
    sqlite_business_db.install(
        monkeypatch, ["CREATE TABLE t_local(id INT)", "INSERT INTO t_local VALUES (1)"]
    )

    async def no_remote(source_code: str, sql: str):
        raise AssertionError("本地查询不应触达远程执行器")

    monkeypatch.setattr(query_service, "execute_remote_select", no_remote)
    session = FakeSession([FakeResult()])  # TablesMeta 查询返回空
    out = asyncio.run(
        run_guarded_select(
            session,  # type: ignore[arg-type]
            _ACTOR,
            _REMOTE_ACL,
            "SELECT id FROM t_local",
            "run_query",
        )
    )
    assert out["rows"] == [[1]]
    assert "source_meta" not in out
    (audit,) = [r for r in session.added if isinstance(r, AuditLog)]
    assert "data_source" not in (audit.details or {})  # 本地查询不追加 data_source 段
    assert "sql" not in (audit.details or {})  # 默认不落 SQL 原文


def test_remote_rows_are_masked(monkeypatch):
    _capture_remote(
        monkeypatch,
        _remote_result(columns=["order_no", "phone"], rows=[["o1", "13800001234"]]),
    )
    _fail_local(monkeypatch)
    session = FakeSession(
        [
            FakeResult(
                [
                    _meta_row(
                        "fact_order_cost",
                        [{"name": "order_no"}, {"name": "phone", "masked": True}],
                        "example",
                    )
                ]
            )
        ]
    )
    out = asyncio.run(
        run_guarded_select(
            session,  # type: ignore[arg-type]
            _ACTOR,
            _REMOTE_ACL,
            "SELECT order_no, phone FROM fact_order_cost",
            "run_query",
        )
    )
    assert out["rows"][0][0] == "o1"
    assert out["rows"][0][1] != "13800001234"  # 远程返回值同样过本地脱敏


def test_list_tables_carries_source():
    session = FakeSession(
        [
            FakeResult(
                [
                    _meta_row("fact_order_cost", ["order_no"], "example"),
                    _meta_row("t_local", ["id"], None),
                ]
            )
        ]
    )
    out = asyncio.run(list_tables_for_acl(session, _REMOTE_ACL))  # type: ignore[arg-type]
    by_name = {t["name"]: t for t in out}
    assert by_name["fact_order_cost"]["source"] == "example"
    assert by_name["t_local"]["source"] == "local"


def test_describe_table_carries_source():
    session = FakeSession(
        [FakeResult([_meta_row("fact_order_cost", ["order_no"], "example")])]
    )
    out = asyncio.run(
        describe_table_for_acl(session, _REMOTE_ACL, "fact_order_cost")  # type: ignore[arg-type]
    )
    assert out["source"] == "example"


# ---------------- 已下线表 ----------------
def _archived(row: TablesMeta) -> TablesMeta:
    row.enabled = False
    return row


@pytest.mark.parametrize("source_code", [None, "example"])
def test_archived_table_query_rejected_before_routing(monkeypatch, source_code):
    """已下线表显式拒查：本地 / 远程都不触达执行器，也不会因 meta 缺失回落本地。"""
    _fail_local(monkeypatch)

    async def no_remote(*a, **k):
        raise AssertionError("已下线表不应触达远程执行器")

    monkeypatch.setattr(query_service, "execute_remote_select", no_remote)
    session = FakeSession(
        [FakeResult([_archived(_meta_row("fact_order_cost", ["order_no"], source_code))])]
    )
    with pytest.raises(TableArchived) as ei:
        asyncio.run(
            run_guarded_select(
                session,  # type: ignore[arg-type]
                _ACTOR,
                _REMOTE_ACL,
                "SELECT order_no FROM fact_order_cost",
                "run_query",
            )
        )
    assert ei.value.code == "TABLE_ARCHIVED"
    assert ei.value.details["tables"] == ["fact_order_cost"]


def test_list_tables_skips_archived():
    session = FakeSession(
        [
            FakeResult(
                [
                    _archived(_meta_row("fact_order_cost", ["order_no"], "example")),
                    _meta_row("t_local", ["id"], None),
                ]
            )
        ]
    )
    out = asyncio.run(list_tables_for_acl(session, _REMOTE_ACL))  # type: ignore[arg-type]
    # 已下线 ≠ 未登记：不列出，也不报 unregistered_meta
    assert [t["name"] for t in out] == ["t_local"]


def test_describe_archived_table_rejected():
    session = FakeSession(
        [FakeResult([_archived(_meta_row("fact_order_cost", ["order_no"], "example"))])]
    )
    with pytest.raises(TableArchived):
        asyncio.run(
            describe_table_for_acl(session, _REMOTE_ACL, "fact_order_cost")  # type: ignore[arg-type]
        )
