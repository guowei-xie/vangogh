"""get_usage_digest：当前 token 的使用摘要（给客户端梳理个人偏好用）。

- 聚合：角色 / 表 / 工具 / 模板的调用次数，模板的高频参数值
- SQL 样本：按 payload_hash 去重并计数，单条与总量都有上限
- 只看本人、成功、MCP 链路的取数；details 只外带 sql / template_code / params
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError
from sqlalchemy.dialects import mysql

from vangogh.common.auth import TokenCtx
from vangogh.gateway import usage_digest
from vangogh.gateway.mcp_handlers import TOOL_REGISTRY, GetUsageDigestReq, get_usage_digest
from vangogh.gateway.usage_digest import build_usage_digest

T0 = datetime(2026, 12, 8, 10, 0, 0)


def _row(i: int, *, tool="run_query", role="ecom-ops-analyst", tables=("orders",), sql="select 1",
         payload_hash=None, **details):
    d = {"sql": sql, **details} if sql is not None else dict(details)
    return SimpleNamespace(
        role_code=role, tool=tool, payload_hash=payload_hash or f"h-{sql}",
        tables=list(tables), details=d, ts=T0 - timedelta(minutes=i),
    )


def _digest(rows, **kw):
    kw.setdefault("days", 30)
    kw.setdefault("max_sql_samples", 30)
    return build_usage_digest(rows, **kw)


def test_digest_aggregates_roles_tables_templates():
    rows = [
        _row(0, tables=("orders", "classes")),
        _row(1, role="financial-analyst", tables=("orders",), sql="select 2"),
        _row(2, tool="run_template_sql", sql="select 3", template_code="tpl_a",
             params={"term": "202611", "top": 10}),
        _row(3, tool="run_template_sql", sql="select 4", template_code="tpl_a",
             params={"term": "202611", "top": 20}),
    ]
    out = _digest(rows)
    assert out["total_calls"] == 4 and out["capped"] is False
    assert out["by_role"][0] == {"role_code": "ecom-ops-analyst", "calls": 3}
    assert out["by_table"][0] == {"table": "orders", "calls": 4}
    assert {t["tool"]: t["calls"] for t in out["by_tool"]} == {"run_query": 2, "run_template_sql": 2}
    tpl = out["by_template"][0]
    assert tpl["template_code"] == "tpl_a" and tpl["calls"] == 2
    assert tpl["top_params"]["term"] == [{"value": "202611", "calls": 2}]
    assert {p["value"] for p in tpl["top_params"]["top"]} == {"10", "20"}


def test_sql_samples_dedup_by_payload_hash_with_count():
    rows = [
        _row(0, sql="select a", payload_hash="A"),
        _row(1, sql="select b", payload_hash="B"),
        _row(2, sql="select b", payload_hash="B"),
        _row(3, sql="select b", payload_hash="B"),
    ]
    out = _digest(rows)
    assert out["distinct_sql"] == 2
    first, second = out["sql_samples"]
    # 出现次数多的排前；last_ts 取最近一次
    assert first["sql"] == "select b" and first["count"] == 3
    assert first["last_ts"] == (T0 - timedelta(minutes=1)).isoformat()
    assert second["sql"] == "select a" and second["count"] == 1


def test_sql_sample_clipped_and_total_budget(monkeypatch):
    long_sql = "select " + "x" * 5000
    out = _digest([_row(0, sql=long_sql)])
    sample = out["sql_samples"][0]
    assert len(sample["sql"]) == usage_digest.SQL_SAMPLE_CHARS and sample["clipped"] is True

    monkeypatch.setattr(usage_digest, "SQL_TOTAL_CHARS", 25)
    rows = [_row(i, sql=f"select {i:010d}") for i in range(5)]  # 每条 17 字
    out = _digest(rows)
    assert len(out["sql_samples"]) == 1
    assert out["distinct_sql"] == 5


def test_max_sql_samples_zero_returns_stats_only():
    out = _digest([_row(0), _row(1, sql="select 2")], max_sql_samples=0)
    assert out["sql_samples"] == [] and out["total_calls"] == 2


def test_truncated_and_oversized_params_are_skipped():
    rows = [
        _row(0, tool="run_template_sql", template_code="tpl_a",
             params={"_truncated": True, "_preview": "{...}"}),
        _row(1, tool="run_template_sql", sql="select 2", template_code="tpl_a",
             params={"ids": list(range(200)), "term": "202611"}),
    ]
    tpl = _digest(rows)["by_template"][0]
    assert tpl["calls"] == 2
    assert set(tpl["top_params"]) == {"term"}


def test_only_whitelisted_detail_keys_leave_the_server():
    rows = [_row(0, data_source="example", client_ip="10.0.0.1", user_agent="x")]
    out = _digest(rows)
    flat = repr(out)
    assert "10.0.0.1" not in flat and "example" not in flat and "user_agent" not in flat


def test_capped_flag_when_scan_limit_reached():
    out = _digest([_row(i, sql=f"select {i}") for i in range(3)], scan_limit=3)
    assert out["capped"] is True and out["scan_limit"] == 3


def test_table_repeated_in_one_call_counts_once():
    out = _digest([_row(0, tables=("orders", "orders", "classes")), _row(1, sql="select 2")])
    assert {t["table"]: t["calls"] for t in out["by_table"]} == {"orders": 2, "classes": 1}


def test_rows_without_details_do_not_break():
    row = SimpleNamespace(role_code=None, tool="run_query", payload_hash=None,
                          tables=None, details=None, ts=None)
    out = _digest([row])
    assert out["total_calls"] == 1 and out["sql_samples"] == [] and out["by_role"] == []


@pytest.mark.parametrize("kwargs", [{"days": 0}, {"days": 91}, {"max_sql_samples": -1},
                                    {"max_sql_samples": 51}, {"role_code": "x"}])
def test_days_and_samples_bounds_rejected(kwargs):
    with pytest.raises(ValidationError):
        GetUsageDigestReq(**kwargs)


def test_query_filters_by_ctx_token_hash_and_ok():
    result = MagicMock()
    result.all.return_value = [_row(0)]
    session = AsyncMock()
    session.execute = AsyncMock(return_value=result)
    ctx = TokenCtx(token_id=7, token_hash="t" * 64, user_label="alice", role_pack_ids=frozenset())

    out = asyncio.new_event_loop().run_until_complete(
        get_usage_digest(session, ctx, GetUsageDigestReq(days=7))
    )
    assert out["days"] == 7 and out["total_calls"] == 1

    stmt = session.execute.call_args.args[0]
    compiled = stmt.compile(dialect=mysql.dialect(), compile_kwargs={"literal_binds": True})
    sql = str(compiled)
    assert f"token_hash = '{'t' * 64}'" in sql
    assert "ok = 1" in sql
    assert "data_app_id IS NULL" in sql and "token_hash IS NOT NULL" in sql  # 客户端来源口径
    assert "'run_query', 'run_template_sql'" in sql
    assert "ORDER BY vangogh_audit_log.ts DESC" in sql
    assert f"LIMIT {usage_digest.SCAN_LIMIT}" in sql


def test_tool_is_script_only_and_read_only():
    td = TOOL_REGISTRY["get_usage_digest"]
    assert td.model_visible is False and td.self_audited is False and td.hits_backend is False
    assert td.annotations.read_only is True
