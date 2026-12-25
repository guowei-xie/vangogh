"""MCP 限流端到端：协议方法不计数；REST 与 JSON-RPC 都执法；UA 不能豁免。"""
from __future__ import annotations

import json

import pytest

from vangogh.gateway import rate_limit
from vangogh.gateway.rate_limit import BurstLimiter


@pytest.fixture(autouse=True)
def _fresh_limiter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rate_limit, "_mcp", BurstLimiter())


def _rpc(client, method: str, params: dict | None = None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    return client.post("/mcp/v1", json=body)


def test_protocol_methods_do_not_count(authed_client) -> None:
    for _ in range(30):
        assert _rpc(authed_client, "initialize", {"protocolVersion": "2025-06-18"}).status_code == 200
        assert _rpc(authed_client, "tools/list").status_code == 200
        assert _rpc(authed_client, "ping").status_code == 200
        assert authed_client.post(
            "/mcp/v1", json={"jsonrpc": "2.0", "method": "notifications/initialized"}
        ).status_code == 202


def test_rate_limited_tool_call_is_tool_error_over_jsonrpc(authed_client) -> None:
    # 参数不合法的调用也计数（限流在参数校验之前），不碰数据库
    for _ in range(10):
        _rpc(authed_client, "tools/call", {"name": "run_query", "arguments": {}})
    r = _rpc(authed_client, "tools/call", {"name": "run_query", "arguments": {}})
    assert r.status_code == 200
    inner = json.loads(r.json()["result"]["content"][0]["text"])
    assert inner["error"]["code"] == "RATE_LIMITED"


def test_rest_also_enforced_and_ua_does_not_bypass(authed_client) -> None:
    for _ in range(10):
        authed_client.post("/mcp/v1/run_query", json={})
    r = authed_client.post(
        "/mcp/v1/run_query", json={}, headers={"User-Agent": "vangogh-doctor/0.1.0"}
    )
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "RATE_LIMITED"
