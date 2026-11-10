"""asset-graph 路由：用量视角按绑定角色收窄、窗口参数透传、权限码已注册。"""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from vangogh.admin.auth import AdminPrincipal
from vangogh.admin.routes import asset_graph as routes
from vangogh.admin.services.analytics.graph_usage import GraphUsage
from vangogh.common.models import RolePack
from vangogh.common.permissions import BUILTIN_OPERATOR_ROLE_PERMS, PERMISSION_CODES


def _principal(*, bound: int | None = None) -> AdminPrincipal:
    return AdminPrincipal(
        username="ops", display_name="ops", is_super=False,
        permission_codes=frozenset({"asset_graph.read"}), source="token",
        user_id=1, bound_role_pack_id=bound,
    )


def _patch(monkeypatch, captured):
    async def fake_usage(session, client, data_app):
        captured["client"], captured["data_app"] = client, data_app
        return GraphUsage()

    async def fake_inputs(session, sources, usage, *, include_draft):
        return "inputs"

    def fake_build(inputs, *, include_draft, scope_role_pack_id):
        captured.update(include_draft=include_draft, scope=scope_role_pack_id)
        return {"nodes": [], "edges": [], "issues": [], "meta": {}}

    monkeypatch.setattr(routes.asset_graph_svc, "load_graph_usage", fake_usage)
    monkeypatch.setattr(routes.asset_graph_svc, "load_inputs", fake_inputs)
    monkeypatch.setattr(routes.asset_graph_svc, "build_graph", fake_build)


def test_permission_registered_and_granted_to_operators():
    assert "asset_graph.read" in PERMISSION_CODES
    assert "asset_graph.read" in BUILTIN_OPERATOR_ROLE_PERMS


async def test_global_view_queries_client_and_data_app_usage(monkeypatch):
    captured: dict = {}
    _patch(monkeypatch, captured)
    resp = await routes.get_asset_graph(
        window_days=7, include_draft=True, session=AsyncMock(), principal=_principal()
    )
    assert captured["client"].role_code is None
    assert captured["data_app"] is not None
    assert (captured["client"].end - captured["client"].start).days == 7
    assert captured["include_draft"] is True and captured["scope"] is None
    assert resp["meta"]["window_days"] == 7


async def test_scoped_view_narrows_usage_to_bound_role(monkeypatch):
    captured: dict = {}
    _patch(monkeypatch, captured)
    session = AsyncMock()
    session.get.return_value = RolePack(id=3, code="ops", name="运营")
    await routes.get_asset_graph(
        window_days=30, include_draft=False, session=session, principal=_principal(bound=3)
    )
    assert captured["client"].role_code == "ops"
    assert captured["data_app"] is None
    assert captured["scope"] == 3


async def test_scoped_view_with_deleted_pack_returns_empty(monkeypatch):
    captured: dict = {}
    _patch(monkeypatch, captured)
    session = AsyncMock()
    session.get.return_value = None
    resp = await routes.get_asset_graph(
        window_days=30, include_draft=False, session=session, principal=_principal(bound=3)
    )
    assert "client" not in captured  # 不能退化成不按角色过滤去查用量
    assert resp["nodes"] == [] and resp["meta"]["scoped"] is True
    assert resp["meta"]["window_days"] == 30


# ---- HTTP 层：query 参数是字符串，直接调路由函数测不出解析问题


def _client(monkeypatch, captured, principal):
    from fastapi.testclient import TestClient

    from vangogh.admin.auth import get_principal
    from vangogh.admin.server import app
    from vangogh.common.db import get_session

    _patch(monkeypatch, captured)

    async def _session():
        yield AsyncMock()

    app.dependency_overrides[get_principal] = lambda: principal
    app.dependency_overrides[get_session] = _session
    return app, TestClient(app)


@pytest.mark.parametrize("days", [7, 30, 90])
def test_http_accepts_supported_windows(monkeypatch, days):
    captured: dict = {}
    app, c = _client(monkeypatch, captured, _principal())
    try:
        r = c.get(f"/admin/api/v1/asset-graph?window_days={days}&include_draft=true")
        assert r.status_code == 200, r.text
        assert r.json()["meta"]["window_days"] == days
        assert captured["include_draft"] is True
    finally:
        app.dependency_overrides.clear()


def test_http_rejects_unsupported_window(monkeypatch):
    app, c = _client(monkeypatch, {}, _principal())
    try:
        r = c.get("/admin/api/v1/asset-graph?window_days=14")
        assert r.status_code == 400
        assert r.json()["error"]["code"] == "BAD_WINDOW"
    finally:
        app.dependency_overrides.clear()


def test_http_requires_permission(monkeypatch):
    p = AdminPrincipal(
        username="x", display_name="x", is_super=False,
        permission_codes=frozenset({"tables.read"}), source="token", user_id=1,
    )
    app, c = _client(monkeypatch, {}, p)
    try:
        r = c.get("/admin/api/v1/asset-graph")
        assert r.status_code == 403
    finally:
        app.dependency_overrides.clear()
