"""验证 gateway / admin FastAPI app 能起、路由表正确。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from vangogh.admin.server import app as admin_app
from vangogh.gateway.server import app as gateway_app


def test_gateway_healthz():
    with TestClient(gateway_app) as c:
        r = c.get("/healthz")
        assert r.status_code == 200
        assert r.json() == {"status": "ok"}


def test_admin_healthz():
    with TestClient(admin_app) as c:
        r = c.get("/healthz")
        assert r.status_code == 200


def test_gateway_requires_auth():
    with TestClient(gateway_app) as c:
        r = c.post("/mcp/v1/list_role_packs", json={})
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "TOKEN_INVALID"


def test_gateway_bad_bearer_header():
    """Authorization 头格式错误必须在触达 DB 前被 401 拦住。"""
    with TestClient(gateway_app) as c:
        r = c.post(
            "/mcp/v1/list_role_packs",
            json={},
            headers={"Authorization": "Basic abc"},
        )
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "TOKEN_INVALID"


def test_admin_routes_registered():
    paths = {r.path for r in admin_app.routes}
    expected = {
        "/admin/api/v1/session",
        "/admin/api/v1/tokens",
        "/admin/api/v1/tables",
        "/admin/api/v1/metrics",
        "/admin/api/v1/sql-templates",
        "/admin/api/v1/methods",
        "/admin/api/v1/role-packs",
        "/admin/api/v1/feedback",
        "/admin/api/v1/audit",
        "/admin/api/v1/system-agents",
        "/admin/api/v1/system-agents/{id}",
        "/admin/api/v1/system-agents/{id}/release",
        "/admin/api/v1/system-agents/{id}/archive",
    }
    assert expected.issubset(paths)


def test_gateway_get_system_agent_registered():
    """Chunk 13：MCP TOOL_REGISTRY 必须暴露 get_system_agent。"""
    from vangogh.gateway.mcp_handlers import TOOL_REGISTRY

    assert "get_system_agent" in TOOL_REGISTRY


def test_role_pack_routes_contract():
    """版本生命周期 + token 指派的路由契约（Chunk 1：PUT /assignment 替代 pin/unpin）。"""
    paths = {r.path for r in admin_app.routes}
    prefix = "/admin/api/v1/role-packs"
    expected = {
        f"{prefix}/{{code}}/versions/{{version}}/release",
        f"{prefix}/{{code}}/versions/{{version}}/unrelease",
        f"{prefix}/{{code}}/versions/{{version}}/assignment",
        f"{prefix}/{{code}}/bound-tokens",
    }
    assert expected.issubset(paths)
    # 旧端点必须删除
    for stale in (
        f"{prefix}/{{code}}/versions/{{version}}/pin-tokens",
        f"{prefix}/{{code}}/versions/{{version}}/unpin-tokens",
    ):
        assert stale not in paths


def test_change_proposal_routes_contract():
    """提案池保留直建、修订与 apply 路由，支持角色包版本走审核链路。"""
    paths = {r.path for r in admin_app.routes}
    prefix = "/admin/api/v1/change-proposals"
    expected = {
        prefix,
        f"{prefix}/{{id}}",
        f"{prefix}/{{id}}/revisions",
        f"{prefix}/{{id}}/select",
        f"{prefix}/{{id}}/apply",
        f"{prefix}/{{id}}/reject",
    }
    assert expected.issubset(paths)


def test_feedback_material_routes_contract():
    paths = {r.path for r in admin_app.routes}
    prefix = "/admin/api/v1/feedback-materials"
    expected = {
        prefix,
        f"{prefix}/{{id}}",
        f"{prefix}/{{id}}/propose",
        f"{prefix}/{{id}}/archive",
        f"{prefix}/{{id}}/restore",
    }
    assert expected.issubset(paths)


def test_mcp_feedback_material_tools_removed():
    """运营工具已从网关下线，素材与提案只走运营后台。"""
    from vangogh.gateway.mcp_handlers import TOOL_REGISTRY

    removed = {
        "list_feedback_materials",
        "get_feedback_material",
        "propose_from_feedback_material",
        "archive_feedback_material",
    }
    assert not (removed & set(TOOL_REGISTRY))


def test_role_pack_models_shape():
    """RolePackVersion 状态二态化；TokenRolePack 承载 pinned_version。"""
    from vangogh.common.models import (
        ChangeProposal,
        FeedbackMaterial,
        RolePackVersion,
        TokenRolePack,
    )

    assert set(RolePackVersion.__table__.c.status.type.enums) == {"draft", "released"}
    assert "pinned_version" in {c.name for c in TokenRolePack.__table__.columns}
    assert "role_pack_version" in ChangeProposal.__table__.c.target_kind.type.enums
    assert "source_material_id" in {c.name for c in ChangeProposal.__table__.columns}
    assert set(FeedbackMaterial.__table__.c.status.type.enums) == {
        "available",
        "consumed",
        "archived",
    }


def test_role_pack_service_surface():
    """service 层导出新的版本切换 + 全量替换指派函数（Chunk 1） + 软删除（archive_role_pack）。"""
    from vangogh.admin.services import role_pack_svc

    for fn in (
        "release_version",
        "unrelease_version",
        "replace_version_assignment",
        "list_bound_tokens",
        "archive_role_pack",
    ):
        assert callable(getattr(role_pack_svc, fn, None))


def test_role_pack_delete_route_registered():
    """DELETE /admin/api/v1/role-packs/{code} 用于软删除（status → archived）。"""
    delete_paths = {
        r.path for r in admin_app.routes
        if hasattr(r, "methods") and "DELETE" in r.methods
    }
    assert "/admin/api/v1/role-packs/{code}" in delete_paths


def test_token_routes_contract():
    """Chunk 1：PUT /tokens/{id}/roles 替代 bind-role/unbind-role。"""
    paths = {r.path for r in admin_app.routes}
    prefix = "/admin/api/v1/tokens"
    assert f"{prefix}/{{token_id}}/roles" in paths
    for stale in (f"{prefix}/{{token_id}}/bind-role", f"{prefix}/{{token_id}}/unbind-role"):
        assert stale not in paths
