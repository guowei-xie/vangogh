"""工作流 contract 标准引用键：形状校验、保存弱告警、compose 包内一致性、被依赖反查。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from vangogh.admin.routes import workflows as wf_routes
from vangogh.admin.auth import AdminPrincipal
from vangogh.admin.schemas import WorkflowPatchReq
from vangogh.admin.services import impact_svc, role_pack_svc, scope_svc
from vangogh.common.asset_validation import validate_asset_payload
from vangogh.common.contract_refs import (
    CONTRACT_REF_KEYS,
    check_contract_refs,
    extract_refs,
    payload_warnings,
    refs_not_in_pack,
)
from vangogh.common.errors import VangoghError
from vangogh.common.models import WorkflowDef
from vangogh.common.permissions import PERMISSION_CODES

from .fake_db import FakeResult, FakeSession


def test_extract_refs_dedupes_and_skips_bad_items():
    refs = extract_refs({
        "depends_on_methods": ["mth_a", "mth_a", 3, "", "mth_b"],
        "depends_on_metrics": "mq_x",  # 形状不对的键当作空
        "required_methods": ["同比归因"],
    })
    assert refs == {"method": ["mth_a", "mth_b"], "metric": []}
    assert extract_refs(None) == {"method": [], "metric": []}


@pytest.mark.parametrize("bad", ["mth_a", [1], [""], {"a": 1}])
def test_workflow_payload_rejects_bad_ref_shape(bad):
    with pytest.raises(VangoghError) as ei:
        validate_asset_payload(
            "workflow",
            {"name": "w", "workflow_md": "x", "contract": {"depends_on_methods": bad}},
        )
    assert ei.value.code == "CONTRACT_REF_BAD_SHAPE"


def test_workflow_payload_accepts_code_list_and_null():
    for contract in ({"depends_on_metrics": ["mq_x"]}, {"depends_on_methods": None}, {}):
        validate_asset_payload("workflow", {"name": "w", "workflow_md": "x", "contract": contract})


async def test_check_contract_refs_reports_missing_and_disabled():
    session = FakeSession(results=[
        FakeResult([("mth_ok", True), ("mth_off", False)]),  # 方法
        FakeResult([]),  # 指标
    ])
    warnings = await check_contract_refs(session, {
        "depends_on_methods": ["mth_ok", "mth_off", "mth_gone"],
        "depends_on_metrics": ["mq_gone"],
    })
    assert [(w["code"], w["ref"]) for w in warnings] == [
        ("CONTRACT_REF_DISABLED", "mth_off"),
        ("CONTRACT_REF_NOT_FOUND", "mth_gone"),
        ("CONTRACT_REF_NOT_FOUND", "mq_gone"),
    ]


async def test_check_contract_refs_skips_query_without_refs():
    session = FakeSession()
    assert await check_contract_refs(session, {"route_rule": "x"}) == []
    assert session.statements == []


def test_refs_not_in_pack():
    warnings = refs_not_in_pack(
        "wf_a",
        {"depends_on_methods": ["mth_in", "mth_out"], "depends_on_metrics": ["mq_out"]},
        {"method": {"mth_in"}, "metric": set()},
    )
    assert [(w["kind"], w["ref"], w["workflow"]) for w in warnings] == [
        ("method", "mth_out", "wf_a"),
        ("metric", "mq_out", "wf_a"),
    ]
    assert all(w["code"] == "COMPOSE_REF_NOT_IN_PACK" for w in warnings)


def test_compose_warnings_from_manifest():
    manifest = {
        "method_codes": ["mth_in"],
        "metric_codes": [],
        "workflows": [
            {"id": "wf_a", "contract": {"depends_on_methods": ["mth_in", "mth_out"]}},
            {"id": "wf_b", "contract": {}},
        ],
    }
    out = role_pack_svc._compose_warnings(manifest)
    assert [(w["workflow"], w["ref"]) for w in out] == [("wf_a", "mth_out")]


def _wf_row(id, code, contract, enabled=True):
    return SimpleNamespace(id=id, code=code, name=code.upper(), enabled=enabled, contract=contract)


async def test_dependent_workflows_by_code():
    session = FakeSession(results=[FakeResult([
        _wf_row(1, "wf_a", {"depends_on_methods": ["mth_x", "mth_y"]}),
        _wf_row(2, "wf_b", {"depends_on_metrics": ["mth_x"]}),  # 同名但键不对
        _wf_row(3, "wf_c", {"depends_on_methods": ["mth_x"]}, enabled=False),
        _wf_row(4, "wf_d", None),
    ])])
    out = await impact_svc.dependent_workflows_by_code(session, "method", ["mth_x", "mth_y", "mth_z"])
    assert {k: [(w["code"], w["enabled"]) for w in v] for k, v in out.items()} == {
        "mth_x": [("wf_a", True), ("wf_c", False)],
        "mth_y": [("wf_a", True)],
    }
    assert len(session.statements) == 1  # 批量也只扫一遍


async def test_dependent_workflows_other_kinds_skip_query():
    session = FakeSession()
    assert await impact_svc.dependent_workflows_by_code(session, "sql_template", ["sql_x"]) == {}
    assert await impact_svc.dependent_workflows_by_code(session, "method", []) == {}
    assert session.statements == []


async def test_payload_warnings_only_for_workflow_contract():
    session = FakeSession(results=[FakeResult([]), FakeResult([])])
    out = await payload_warnings(
        session, "workflow", {"contract": {"depends_on_methods": ["mth_gone"]}}
    )
    assert [w["ref"] for w in out] == ["mth_gone"]
    assert await payload_warnings(FakeSession(), "metric", {"x": 1}) == []
    # update 不带 contract：沿用现状，不重复告警
    assert await payload_warnings(FakeSession(), "workflow", {"name": "w"}) == []


@pytest.fixture
def patch_workflow(monkeypatch):
    """调工作流 PATCH 端点（绕过 scope 门槛），返回 (row, session, 调用协程)。"""

    async def _no_scope(*a, **kw):
        return None

    monkeypatch.setattr(scope_svc, "ensure_can_land", _no_scope)
    ep = next(
        r.endpoint for r in wf_routes.router.routes
        if r.path == "/workflows/{id}" and "PATCH" in r.methods
    )
    principal = AdminPrincipal(
        username="ops", display_name="ops", is_super=True,
        permission_codes=PERMISSION_CODES, source="token", user_id=1,
    )

    def call(contract, *extra_results):
        row = WorkflowDef(id=1, code="wf_a", name="w", workflow_md="x", contract={}, enabled=True)
        session = FakeSession(results=[FakeResult([row]), *extra_results])
        coro = ep(id=1, req=WorkflowPatchReq(contract=contract), session=session, principal=principal)
        return row, session, coro

    return call


async def test_workflow_patch_returns_warnings(patch_workflow):
    _, session, coro = patch_workflow({"depends_on_methods": ["mth_gone"]}, FakeResult([]))
    out = await coro
    assert out["ok"] is True and session.committed
    assert [w["code"] for w in out["warnings"]] == ["CONTRACT_REF_NOT_FOUND"]


async def test_workflow_patch_rejects_bad_shape_before_write(patch_workflow):
    row, session, coro = patch_workflow({"depends_on_methods": "mth_a"})
    with pytest.raises(VangoghError) as ei:
        await coro
    assert ei.value.code == "CONTRACT_REF_BAD_SHAPE"
    assert row.contract == {} and not session.committed


def test_audit_script_keys_match_server():
    """运营 skill 的 audit.py 独立分发不能 import 服务端，这里卡住两份键约定漂移。"""
    from .test_audit_scanners import audit

    assert audit.CONTRACT_REF_KEYS == CONTRACT_REF_KEYS
    contract = {"depends_on_methods": ["mth_a", "mth_a", 1, ""], "depends_on_metrics": "mq_x"}
    by_key = audit._contract_refs(contract)
    assert {CONTRACT_REF_KEYS[k]: v for k, v in by_key.items()} == {
        k: v for k, v in extract_refs(contract).items() if v
    }


def test_http_dependents_route_not_shadowed_by_id(monkeypatch):
    """/methods/dependents 必须注册在 /methods/{id} 之前，否则 422（dependents 不是 int）。"""
    from unittest.mock import AsyncMock

    from fastapi.testclient import TestClient

    from vangogh.admin.auth import get_principal
    from vangogh.admin.server import app
    from vangogh.common.db import get_session

    captured = {}

    async def fake(session, kind, codes):
        captured.update(kind=kind, codes=codes)
        return {"mth_a": [{"id": 1, "code": "wf_a", "name": "w", "enabled": True}]}

    async def _session():
        yield AsyncMock()

    monkeypatch.setattr(impact_svc, "dependent_workflows_by_code", fake)
    app.dependency_overrides[get_principal] = lambda: AdminPrincipal(
        username="ops", display_name="ops", is_super=True,
        permission_codes=PERMISSION_CODES, source="token", user_id=1,
    )
    app.dependency_overrides[get_session] = _session
    try:
        r = TestClient(app).get("/admin/api/v1/methods/dependents?codes=mth_a,%20mth_b,,mth_a")
        assert r.status_code == 200, r.text
        assert r.json()["mth_a"][0]["code"] == "wf_a"
        assert captured == {"kind": "method", "codes": ["mth_a", "mth_b"]}
    finally:
        app.dependency_overrides.clear()


# ---- 后台直写的部分更新：成组字段（sql + params_schema）拿行上现值补齐再校验
_JINJA_SQL = "select * from t where dt = {{ dt }}"
_DT_SCHEMA = [{"name": "dt", "type": "string", "required": True}]


@pytest.fixture
def patch_sql_template(monkeypatch):
    from vangogh.admin.routes import content as st_routes
    from vangogh.admin.schemas import SqlTemplatePatchReq
    from vangogh.common.models import SqlTemplate

    async def _no_scope(*a, **kw):
        return None

    monkeypatch.setattr(scope_svc, "ensure_can_land", _no_scope)
    ep = next(
        r.endpoint for r in st_routes.router.routes
        if r.path == "/sql-templates/{id}" and "PATCH" in r.methods
    )
    principal = AdminPrincipal(
        username="ops", display_name="ops", is_super=True,
        permission_codes=PERMISSION_CODES, source="token", user_id=1,
    )

    def call(**changes):
        row = SqlTemplate(id=1, code="sql_a", name="t", sql=_JINJA_SQL,
                          params_schema=_DT_SCHEMA, enabled=True)
        session = FakeSession(results=[FakeResult([row])])
        coro = ep(id=1, req=SqlTemplatePatchReq(**changes), session=session, principal=principal)
        return session, coro

    return call


async def test_sql_template_patch_sql_only_uses_stored_schema(patch_sql_template):
    session, coro = patch_sql_template(sql=_JINJA_SQL + " and 1 = 1")
    assert (await coro)["ok"] is True and session.committed


async def test_sql_template_patch_schema_only_still_lints_stored_sql(patch_sql_template):
    session, coro = patch_sql_template(params_schema=[])
    with pytest.raises(VangoghError) as ei:
        await coro
    assert ei.value.code == "TEMPLATE_SCHEMA_REQUIRED"
    assert not session.committed


async def test_sql_template_patch_unrelated_field_skips_lint(patch_sql_template):
    session, coro = patch_sql_template(name="新名")
    assert (await coro)["ok"] is True
