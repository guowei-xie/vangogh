"""MCP 通道的结果上限：默认行数、总大小、单元格长度，以及 truncated 口径。"""
from __future__ import annotations

import json

from vangogh.common.config import BusinessMysqlCfg
from vangogh.gateway.mcp_handlers import brief_description
from vangogh.gateway.query_service import ResultLimits, apply_result_limits

_LIMITS = ResultLimits(default_limit=200, max_bytes=102400, max_cell_chars=2000)


def test_not_truncated_when_under_all_limits() -> None:
    rows, meta = apply_result_limits(["a"], [[1], [2]], 200, _LIMITS)
    assert rows == [[1], [2]]
    assert meta["truncated"] is False and meta["truncate_reason"] is None
    assert "hint" not in meta


def test_row_limit_reached_counts_as_truncated() -> None:
    """默认 LIMIT 截掉结果时 auto_limit_truncated 仍是 false；truncated 要能标出来。"""
    data = [[i] for i in range(200)]
    rows, meta = apply_result_limits(["a"], data, 200, _LIMITS)
    assert len(rows) == 200
    assert meta["truncated"] is True and meta["truncate_reason"] == "row_limit"
    assert "WHERE" in meta["hint"]


def test_size_limit_cuts_on_whole_rows() -> None:
    big = "x" * 1500
    data = [[i, big] for i in range(200)]
    rows, meta = apply_result_limits(["id", "txt"], data, 1000, _LIMITS)
    assert 0 < len(rows) < 200
    assert meta["truncated"] is True and meta["truncate_reason"] == "size_limit"
    assert meta["rows_before_cut"] == 200
    payload = json.dumps({"columns": ["id", "txt"], "rows": rows}, ensure_ascii=False)
    assert len(payload.encode()) <= _LIMITS.max_bytes + 100
    assert rows[-1][0] == len(rows) - 1, "只保留完整的前若干行"


def test_long_cell_is_clipped_with_marker() -> None:
    rows, meta = apply_result_limits(["t"], [["长" * 5000]], 200, _LIMITS)
    cell = rows[0][0]
    assert cell.startswith("长" * 2000) and "原长 5000 字" in cell
    assert meta["cells_truncated"] == 1
    assert meta["truncated"] is False, "只截单元格不算丢行"


def test_mcp_defaults_are_separate_from_external_api() -> None:
    cfg = BusinessMysqlCfg()
    assert cfg.mcp_default_limit == 5000
    assert cfg.default_limit == 1000, "对外取数接口的默认值不跟着改"
    assert cfg.mcp_max_result_bytes == 1048576


def test_brief_description_takes_first_sentence() -> None:
    assert brief_description("订单主事实表。每行一个订单。") == "订单主事实表…"
    assert brief_description("只有一句") == "只有一句"
    assert brief_description("只有一句。") == "只有一句"
    assert brief_description("长" * 120).endswith("…")
    assert len(brief_description("长" * 120)) == 81
    assert brief_description("") == ""


async def _limits_seen(monkeypatch, transport: str | None):
    from vangogh.common.auth import TokenCtx
    from vangogh.gateway import mcp_handlers, request_meta

    seen = {}

    async def fake_select(session, actor, acl, sql, tool, *, audit_details=None, limits=None):
        seen["limits"] = limits
        return {}

    class _Role:
        id, code = 1, "r"

    async def fake_resolve(*a):
        return _Role()

    async def fake_acl(*a):
        return None

    monkeypatch.setattr(mcp_handlers, "run_guarded_select", fake_select)
    monkeypatch.setattr(mcp_handlers, "resolve_role", fake_resolve)
    monkeypatch.setattr(mcp_handlers, "load_role_acl", fake_acl)
    token = request_meta._meta.set({"transport": transport} if transport else None)
    try:
        ctx = TokenCtx(token_id=1, token_hash="t", user_label="u", role_pack_ids=frozenset({1}))
        await mcp_handlers.run_query(None, ctx, mcp_handlers.RunQueryReq(role_code="r", sql="SELECT 1"))
    finally:
        request_meta._meta.reset(token)
    return seen["limits"]


async def test_jsonrpc_run_query_passes_mcp_limits(monkeypatch) -> None:
    limits = await _limits_seen(monkeypatch, "jsonrpc")
    assert limits == ResultLimits.for_mcp()
    assert limits.default_limit == 5000


async def test_rest_run_query_has_no_model_limits(monkeypatch) -> None:
    assert await _limits_seen(monkeypatch, "rest") is None, "脚本通道不套模型上下文的上限"


async def test_unknown_transport_defaults_to_model_limits(monkeypatch) -> None:
    assert await _limits_seen(monkeypatch, None) == ResultLimits.for_mcp()
