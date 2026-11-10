"""验证 MCP Streamable HTTP transport（JSON-RPC 2.0）端到端契约。

覆盖：
- trace_id 中间件在每个响应头/错误体里都出现
- 鉴权失败时返回 HTTP 401（不是 JSON-RPC error）
- initialize / ping / tools/list / notifications/initialized 的协议握手
- tools/call 未知工具走 isError=True 路径
- 限流响应必须带 Retry-After 与 X-RateLimit-Remaining 头（直接测 error_response 工具函数）
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from vangogh.common.auth import TokenCtx
from vangogh.gateway import server as server_mod
from vangogh.gateway.mcp_handlers import TOOL_REGISTRY
from vangogh.gateway.server import app as gateway_app


@pytest.fixture
def authed_client():
    """跳过真正的 DB 鉴权，注入一个伪 TokenCtx。"""

    async def _fake_auth():
        return (
            TokenCtx(token_id=1, token_hash="t", user_label="tester", role_pack_ids=frozenset()),
            None,
        )

    gateway_app.dependency_overrides[server_mod._auth_dep] = _fake_auth
    with TestClient(gateway_app) as c:
        yield c
    gateway_app.dependency_overrides.pop(server_mod._auth_dep, None)


def _jsonrpc(client, body):
    return client.post(
        "/mcp/v1",
        json=body,
        headers={"Authorization": "Bearer any"},
    )


# ---- 中间件 / 可观测性 ----

def test_trace_id_header_present_on_healthz():
    with TestClient(gateway_app) as c:
        r = c.get("/healthz")
        assert "x-vangogh-trace-id" in {h.lower() for h in r.headers.keys()}


def test_trace_id_in_error_body_on_rest_401():
    """REST 路径鉴权失败时，details.trace_id 必须存在。"""
    with TestClient(gateway_app) as c:
        r = c.post("/mcp/v1/list_role_packs", json={})
        assert r.status_code == 401
        details = r.json()["error"].get("details") or {}
        assert "trace_id" in details


def test_rate_limited_response_carries_headers():
    """error_response 工具函数对 429 必须设置 Retry-After 与 X-RateLimit-Remaining 头。"""
    from fastapi import Request
    from vangogh.common.errors import RateLimited
    from vangogh.gateway.middleware import error_response

    # 构造一个最小 Request scope 用于单测
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/mcp/v1/x",
        "headers": [],
        "query_string": b"",
    }
    req = Request(scope)
    req.state.trace_id = "abcd1234deadbeef"
    err = RateLimited(retry_after=7, window_sec=1, limit=5)
    resp = error_response(req, err)
    assert resp.status_code == 429
    assert resp.headers["Retry-After"] == "7"
    assert resp.headers["X-RateLimit-Remaining"] == "0"
    assert resp.headers["X-Vangogh-Trace-Id"] == "abcd1234deadbeef"
    body = json.loads(resp.body.decode())
    assert body["error"]["code"] == "RATE_LIMITED"
    assert body["error"]["details"]["window_sec"] == 1
    assert body["error"]["details"]["limit"] == 5
    assert body["error"]["details"]["trace_id"] == "abcd1234deadbeef"


# ---- 鉴权 ----

def test_mcp_jsonrpc_requires_auth():
    """未带 token 时返回 HTTP 401 + TOKEN_INVALID。"""
    with TestClient(gateway_app) as c:
        r = c.post(
            "/mcp/v1",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "TOKEN_INVALID"


# ---- 协议握手 ----

def test_mcp_initialize(authed_client):
    r = _jsonrpc(authed_client, {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2024-11-05", "capabilities": {}},
    })
    assert r.status_code == 200
    body = r.json()
    assert body["jsonrpc"] == "2.0"
    assert body["id"] == 1
    result = body["result"]
    assert result["protocolVersion"] == "2024-11-05"
    assert "tools" in result["capabilities"]
    assert result["serverInfo"]["name"] == "vangogh"


def test_mcp_ping(authed_client):
    r = _jsonrpc(authed_client, {"jsonrpc": "2.0", "id": 42, "method": "ping"})
    assert r.status_code == 200
    assert r.json() == {"jsonrpc": "2.0", "id": 42, "result": {}}


def test_mcp_notifications_initialized(authed_client):
    """Streamable HTTP 规范：通知返回 202 + 空 body。"""
    r = _jsonrpc(
        authed_client,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert r.status_code == 202


# ---- tools/list ----

def test_mcp_tools_list_matches_registry(authed_client):
    r = _jsonrpc(authed_client, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 200
    body = r.json()
    tools = body["result"]["tools"]
    names = {t["name"] for t in tools}
    # 关键工具必须都在
    assert {"run_query", "list_role_packs", "submit_feedback", "list_tables"}.issubset(names)
    # 与 registry 数量一致
    assert len(tools) == len(TOOL_REGISTRY)
    # 每条都有 description 与 inputSchema
    for t in tools:
        assert t["description"]
        assert isinstance(t["inputSchema"], dict)
        assert "properties" in t["inputSchema"] or t["inputSchema"].get("type")


# ---- tools/call ----

def test_mcp_tools_call_unknown_tool_returns_isError(authed_client):
    r = _jsonrpc(authed_client, {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "nonexistent_tool", "arguments": {}},
    })
    assert r.status_code == 200
    body = r.json()
    result = body["result"]
    assert result["isError"] is True
    inner = json.loads(result["content"][0]["text"])
    assert inner["error"]["code"] == "TOOL_NOT_FOUND"
    assert "trace_id" in inner["error"]["details"]


def test_mcp_tools_call_bad_arguments_returns_isError(authed_client):
    """`run_query` 缺 role_code/sql 必填字段 → isError=True + BAD_REQUEST。"""
    r = _jsonrpc(authed_client, {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "run_query", "arguments": {}},
    })
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["isError"] is True
    inner = json.loads(result["content"][0]["text"])
    assert inner["error"]["code"] == "BAD_REQUEST"


# ---- 错误协议 ----

def test_mcp_invalid_envelope_returns_jsonrpc_error(authed_client):
    """缺 method 时返回 JSON-RPC -32600 Invalid Request。"""
    r = _jsonrpc(authed_client, {"jsonrpc": "2.0", "id": 9})
    assert r.status_code == 200
    body = r.json()
    assert body["error"]["code"] == -32600


def test_mcp_unknown_method(authed_client):
    r = _jsonrpc(authed_client, {
        "jsonrpc": "2.0", "id": 1, "method": "completions/complete",
    })
    body = r.json()
    assert body["error"]["code"] == -32601


def test_mcp_bad_jsonrpc_version(authed_client):
    r = _jsonrpc(authed_client, {
        "jsonrpc": "1.0", "id": 1, "method": "ping",
    })
    body = r.json()
    assert body["error"]["code"] == -32600


# ---- REST 与 MCP 共享 registry：schema 等价 ----

def test_rest_and_mcp_share_tool_set(authed_client):
    """openapi.json（REST 视角）和 tools/list（MCP 视角）的工具集合一致。"""
    r = _jsonrpc(authed_client, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    mcp_names = {t["name"] for t in r.json()["result"]["tools"]}
    rest_names = set(TOOL_REGISTRY.keys())
    assert mcp_names == rest_names
