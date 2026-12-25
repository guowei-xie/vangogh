"""第五段（#35–#41）协议层契约：新旧两代协议、通知、Origin、401、取消、审计来源。"""
from __future__ import annotations

import asyncio
import base64
import dataclasses
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from vangogh.common.auth import TokenCtx
from vangogh.gateway import cancellation, mcp_handlers, request_meta, tool_audit
from vangogh.gateway.mcp_jsonrpc import (
    MODERN_PROTOCOL_VERSIONS,
    SUPPORTED_PROTOCOL_VERSIONS,
)
from vangogh.gateway.server import app as gateway_app

V = MODERN_PROTOCOL_VERSIONS[-1]


def _modern(client, method, params=None, *, rid=1, headers=None, version=V):
    p = dict(params or {})
    p["_meta"] = {
        "io.modelcontextprotocol/protocolVersion": version,
        "io.modelcontextprotocol/clientCapabilities": {},
        "io.modelcontextprotocol/clientInfo": {"name": "test-client", "version": "9.9"},
    }
    h = {"Authorization": "Bearer any", "MCP-Protocol-Version": version, "Mcp-Method": method}
    if method == "tools/call":
        h["Mcp-Name"] = p.get("name", "")
    h.update(headers or {})
    h = {k: v for k, v in h.items() if v is not None}
    body = {"jsonrpc": "2.0", "method": method, "params": p}
    if rid is not None:
        body["id"] = rid
    return client.post("/mcp/v1", json=body, headers=h)


def _legacy(client, body, headers=None):
    return client.post("/mcp/v1", json=body, headers={"Authorization": "Bearer any", **(headers or {})})


# ---- #35 server/discover 与新协议分流 ----

def test_discover_result_shape(authed_client):
    r = _modern(authed_client, "server/discover")
    assert r.status_code == 200
    res = r.json()["result"]
    assert res["resultType"] == "complete"
    assert set(MODERN_PROTOCOL_VERSIONS) <= set(res["supportedVersions"])
    assert res["capabilities"] == {"tools": {}}
    assert "role_code" in res["instructions"]
    assert res["ttlMs"] > 0 and res["cacheScope"] == "private"
    assert res["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "vangogh"


def test_discover_without_meta_still_answers(authed_client):
    r = _legacy(authed_client, {"jsonrpc": "2.0", "id": 1, "method": "server/discover"})
    assert r.status_code == 200 and "supportedVersions" in r.json()["result"]


def test_modern_tools_list_has_result_type_and_cache_hints(authed_client):
    res = _modern(authed_client, "tools/list").json()["result"]
    assert res["resultType"] == "complete" and res["ttlMs"] > 0 and res["tools"]


def test_modern_missing_version_header_is_400(authed_client):
    r = _modern(authed_client, "tools/list", headers={"MCP-Protocol-Version": None})
    assert r.status_code == 400 and r.json()["error"]["code"] == -32020


def test_modern_header_meta_mismatch_is_400(authed_client):
    r = _modern(authed_client, "tools/list", headers={"MCP-Protocol-Version": "2025-06-18"})
    assert r.status_code == 400 and r.json()["error"]["code"] == -32020


def test_modern_unsupported_version_lists_supported(authed_client):
    r = _modern(authed_client, "tools/list", version="1999-01-01")
    assert r.status_code == 400
    err = r.json()["error"]
    assert err["code"] == -32022
    assert err["data"] == {"supported": list(SUPPORTED_PROTOCOL_VERSIONS), "requested": "1999-01-01"}


def test_modern_method_header_mismatch_is_400(authed_client):
    r = _modern(authed_client, "tools/list", headers={"Mcp-Method": "tools/call"})
    assert r.status_code == 400 and r.json()["error"]["code"] == -32020


def test_modern_name_header_mismatch_is_400(authed_client):
    r = _modern(authed_client, "tools/call", {"name": "list_role_packs", "arguments": {}},
                headers={"Mcp-Name": "run_query"})
    assert r.status_code == 400 and r.json()["error"]["code"] == -32020


def test_modern_base64_header_is_decoded(authed_client):
    enc = "=?base64?" + base64.b64encode(b"tools/list").decode() + "?="
    r = _modern(authed_client, "tools/list", headers={"Mcp-Method": enc})
    assert r.status_code == 200


def test_modern_unknown_method_is_404(authed_client):
    for m in ("subscriptions/listen", "resources/list"):
        r = _modern(authed_client, m)
        assert r.status_code == 404 and r.json()["error"]["code"] == -32601


def test_legacy_unknown_method_stays_200(authed_client):
    r = _legacy(authed_client, {"jsonrpc": "2.0", "id": 1, "method": "resources/list"})
    assert r.status_code == 200 and r.json()["error"]["code"] == -32601


def test_legacy_followup_with_bad_version_header_is_400(authed_client):
    r = _legacy(authed_client, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={"MCP-Protocol-Version": "1999-01-01"})
    assert r.status_code == 400 and r.json()["error"]["code"] == -32022


def test_legacy_followup_with_known_version_header_ok(authed_client):
    r = _legacy(authed_client, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={"MCP-Protocol-Version": "2025-06-18"})
    res = r.json()["result"]
    assert r.status_code == 200 and "resultType" not in res and res["tools"]


def test_initialize_never_negotiates_modern_version(authed_client):
    """新协议没有握手；用 initialize 请求新版本时回旧协议里最新的版本。"""
    r = _legacy(authed_client, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                "params": {"protocolVersion": V, "capabilities": {}}})
    assert r.json()["result"]["protocolVersion"] == "2025-11-25"


# ---- #37 通知与错误形态 ----

def test_idless_tool_call_is_not_executed(authed_client, monkeypatch):
    called = []

    async def boom(*a, **k):
        called.append(1)
        raise AssertionError("不应执行")

    monkeypatch.setattr(tool_audit, "invoke_tool", boom)
    r = _legacy(authed_client, {"jsonrpc": "2.0", "method": "tools/call",
                                "params": {"name": "list_role_packs", "arguments": {}}})
    assert r.status_code == 400 and r.json()["error"]["code"] == -32600
    r = _legacy(authed_client, {"jsonrpc": "2.0", "id": None, "method": "tools/call",
                                "params": {"name": "list_role_packs", "arguments": {}}})
    assert r.status_code == 400
    assert called == []


def test_notifications_return_202(authed_client):
    for m in ("notifications/initialized", "notifications/cancelled"):
        r = _legacy(authed_client, {"jsonrpc": "2.0", "method": m, "params": {"requestId": 5}})
        assert r.status_code == 202 and r.content == b""


def test_rest_platform_db_error_matches_mcp(authed_client, monkeypatch):
    async def db_down(session, ctx, req):
        raise OperationalError("SELECT 1", {}, Exception("Lost connection"))

    _swap_handler(monkeypatch, "list_role_packs", db_down)
    monkeypatch.setattr(tool_audit, "write_audit", _noop_audit)
    rest = authed_client.post("/mcp/v1/list_role_packs", json={})
    rpc = _legacy(authed_client, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                  "params": {"name": "list_role_packs", "arguments": {}}})
    rpc_code = json.loads(rpc.json()["result"]["content"][0]["text"])["error"]["code"]
    assert rest.json()["error"]["code"] == rpc_code == "PLATFORM_DB_ERROR"


def _swap_handler(monkeypatch, name, handler):
    td = dataclasses.replace(mcp_handlers.TOOL_REGISTRY[name], handler=handler)
    monkeypatch.setitem(mcp_handlers.TOOL_REGISTRY, name, td)


async def _noop_audit(*a, **k):
    return None


# ---- #38 Origin 与 401 ----

def test_origin_absent_allowed_present_unknown_forbidden(authed_client):
    ok = _legacy(authed_client, {"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert ok.status_code == 200
    bad = _legacy(authed_client, {"jsonrpc": "2.0", "id": 1, "method": "ping"},
                  headers={"Origin": "https://evil.example"})
    assert bad.status_code == 403 and bad.json()["error"]["code"] == -32600
    assert "x-vangogh-trace-id" in bad.headers
    rest = authed_client.post("/mcp/v1/list_role_packs", json={},
                              headers={"Origin": "https://evil.example"})
    assert rest.status_code == 403 and rest.json()["error"]["code"] == "ORIGIN_FORBIDDEN"


def test_origin_in_allowlist_passes(authed_client, monkeypatch):
    from vangogh.common.config import get_config

    monkeypatch.setattr(get_config().server, "allowed_origins", ["https://ok.example"])
    r = _legacy(authed_client, {"jsonrpc": "2.0", "id": 1, "method": "ping"},
                headers={"Origin": "https://ok.example/"})
    assert r.status_code == 200


def test_origin_check_only_on_mcp_routes():
    with TestClient(gateway_app) as c:
        assert c.get("/healthz", headers={"Origin": "https://evil.example"}).status_code == 200


def test_401_carries_www_authenticate():
    with TestClient(gateway_app) as c:
        r = c.post("/mcp/v1", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert r.status_code == 401
        assert r.headers["www-authenticate"].startswith("Bearer")
        r = c.post("/mcp/v1/list_role_packs", json={})
        assert r.status_code == 401 and "www-authenticate" in r.headers


# ---- #39 取消 ----

class _FakeRequest:
    def __init__(self, gone_after: int):
        self.calls = 0
        self.gone_after = gone_after

    async def is_disconnected(self):
        self.calls += 1
        return self.calls >= self.gone_after


def test_run_watched_cancels_on_disconnect(monkeypatch):
    monkeypatch.setattr(cancellation, "POLL_S", 0.01)
    seen = {}

    async def slow():
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            seen["cancelled"] = True
            raise

    async def main():
        with pytest.raises(cancellation.ClientGoneError):
            await cancellation.run_watched(_FakeRequest(gone_after=2), slow())

    asyncio.run(main())
    assert seen == {"cancelled": True}


def test_cancel_notification_cancels_inflight(monkeypatch):
    monkeypatch.setattr(cancellation, "POLL_S", 0.01)
    key = cancellation.inflight_key("t", 7)

    async def main():
        async def slow():
            await asyncio.sleep(5)

        async def cancel_soon():
            await asyncio.sleep(0.05)
            assert cancellation.cancel_inflight(key)

        canceller = asyncio.ensure_future(cancel_soon())
        with pytest.raises(cancellation.RequestCancelledError):
            await cancellation.run_watched(_FakeRequest(gone_after=10**9), slow(), key=key)
        await canceller
        assert key not in cancellation._inflight

    asyncio.run(main())


def test_outer_cancel_waits_for_child_cleanup(monkeypatch):
    """外层被取消（如服务器关闭）时，要等子任务收尾（KILL / 写审计）完成后才退出。"""
    monkeypatch.setattr(cancellation, "POLL_S", 0.01)
    seen = {}

    async def slow():
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            await asyncio.sleep(0.05)  # 模拟收尾里的 await（KILL QUERY、写审计）
            seen["cleanup_done"] = True
            raise

    async def main():
        outer = asyncio.ensure_future(
            cancellation.run_watched(_FakeRequest(gone_after=10**9), slow()))
        await asyncio.sleep(0.03)
        outer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await outer
        seen["outer_done_after_cleanup"] = seen.get("cleanup_done", False)

    asyncio.run(main())
    assert seen == {"cleanup_done": True, "outer_done_after_cleanup": True}


def test_inflight_key_distinguishes_int_and_str():
    assert cancellation.inflight_key("t", 1) != cancellation.inflight_key("t", "1")


def test_run_select_kills_query_on_cancel(monkeypatch):
    """查询进行中被取消：KILL QUERY，连接不回池，取消照常抛出。"""
    from vangogh.common import business_mysql as bm

    killed = []

    class _Cur:
        description = None

        async def execute(self, sql, args):
            await asyncio.sleep(5)

    class _Conn:
        closed = False

        def thread_id(self):
            return 42

        async def cursor(self, cls=None):
            return _Cur()

        def close(self):
            self.closed = True

    conn = _Conn()

    class _Pool:
        async def acquire(self):
            return conn

        def release(self, c):
            pass

    async def fake_pool(cfg):
        return _Pool()

    async def fake_kill(pool, tid):
        killed.append(tid)

    monkeypatch.setattr(bm, "_get_pool", fake_pool)
    monkeypatch.setattr(bm, "_kill_query", fake_kill)

    async def main():
        task = asyncio.ensure_future(bm.run_select("SELECT SLEEP(5)"))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert killed == [42] and conn.closed


def test_cancelled_call_is_audited_even_for_self_audited_tool(monkeypatch):
    rows = []

    async def fake_write(session, **kw):
        rows.append(kw)

    async def slow(session, ctx, req):
        await asyncio.sleep(5)

    monkeypatch.setattr(tool_audit, "write_audit", fake_write)
    td = dataclasses.replace(mcp_handlers.TOOL_REGISTRY["run_query"], handler=slow)
    assert td.self_audited
    ctx = TokenCtx(token_id=1, token_hash="t", user_label="u", role_pack_ids=frozenset())

    async def main():
        task = asyncio.ensure_future(tool_audit.invoke_tool(None, ctx, td, None))
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert len(rows) == 1 and rows[0]["err_code"] == "CANCELLED" and rows[0]["ok"] is False


# ---- #40 审计来源 ----

def test_audit_details_carry_request_meta(authed_client, monkeypatch):
    rows = []

    async def fake_write(session, **kw):
        from vangogh.gateway.request_meta import current_request_meta
        rows.append({**current_request_meta(), **(kw.get("details") or {})})

    async def ok(session, ctx, req):
        return []

    _swap_handler(monkeypatch, "list_role_packs", ok)
    monkeypatch.setattr(tool_audit, "write_audit", fake_write)
    _modern(authed_client, "tools/call", {"name": "list_role_packs", "arguments": {}},
            headers={"X-Vangogh-Client": "vangogh-claude-code/0.2.0"})
    authed_client.post("/mcp/v1/list_role_packs", json={}, headers={"User-Agent": "vangogh-doctor/0.2.0"})
    rpc, rest = rows
    assert rpc["transport"] == "jsonrpc" and rpc["client"] == "vangogh-claude-code/0.2.0"
    assert rpc["protocol_version"] == V and rpc["client_info"]["name"] == "test-client"
    assert rest["transport"] == "rest" and rest["client"] == "vangogh-doctor/0.2.0"


def test_write_audit_merges_meta_without_overriding_explicit_keys():
    from vangogh.gateway import audit

    added = []

    class _S:
        def add(self, row):
            added.append(row)

        async def commit(self):
            pass

    async def main():
        request_meta.set_request_meta(transport="jsonrpc", client="c/1")
        await audit.write_audit(_S(), token_hash="t", role_pack_id=None, tool="x", payload=None,
                                tables=None, ok=True, err_code=None, latency_ms=1,
                                details={"transport": "rest", "sql": "SELECT 1"})

    asyncio.run(main())
    assert added[0].details == {"transport": "rest", "client": "c/1", "sql": "SELECT 1"}
