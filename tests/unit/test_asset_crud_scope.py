"""资产直写路由（_asset_crud / tables）的落地门槛：服务端兜底，不依赖 operate 技能红线。

绑定运营对被其他角色包引用的资产 PATCH/enable/disable → 403；
POST 全新 code 放行、创建他人角色的 system_prompt → 403；表元数据直写同理。
"""
from __future__ import annotations

import pytest
from pydantic import BaseModel

from vangogh.admin.auth import AdminPrincipal
from vangogh.admin.routes._asset_crud import AssetCrudSpec, make_asset_router
from vangogh.admin.routes.tables import (
    disable_table,
    enable_table,
    get_table,
    list_tables,
    patch_table,
)
from vangogh.admin.schemas import TableMetaUpdateReq
from vangogh.common.errors import ScopeDenied, VangoghError
from vangogh.common.models import (
    MetricDef,
    RolePack,
    RolePackVersion,
    SystemPromptDef,
    TablesMeta,
)
from vangogh.common.permissions import PERMISSION_CODES

from .fake_db import FakeResult, FakeSession


def _principal(bound: int | None = None) -> AdminPrincipal:
    return AdminPrincipal(
        username="ops",
        display_name="ops",
        is_super=False,
        permission_codes=PERMISSION_CODES,
        source="token",
        user_id=1,
        bound_role_pack_id=bound,
    )


def _rp(id: int, code: str) -> RolePack:
    return RolePack(id=id, code=code, name=code.upper(), status="active")


def _impact(manifest_by_pack: dict[int, dict]):
    pairs = [
        (
            RolePackVersion(
                role_pack_id=pid, version="1", manifest_json=m, status="released"
            ),
            _rp(pid, f"rp{pid}"),
        )
        for pid, m in manifest_by_pack.items()
    ]
    return [FakeResult(pairs), FakeResult([])]


class _MetricCreateReq(BaseModel):
    code: str
    name: str
    definition: str


class _MetricPatchReq(BaseModel):
    name: str | None = None


_METRIC_SPEC = AssetCrudSpec(
    prefix="/metrics",
    label="指标",
    asset_kind="metric",
    model=MetricDef,
    req_create=_MetricCreateReq,
    req_patch=_MetricPatchReq,
    code_404="METRIC_NOT_FOUND",
    code_409="METRIC_EXISTS",
    detail_fields=("id", "code", "name"),
)


def _endpoint(router, method: str, path: str):
    for r in router.routes:
        if r.path == path and method in r.methods:
            return r.endpoint
    raise AssertionError(f"route {method} {path} not found")


def _metric_row() -> MetricDef:
    return MetricDef(
        id=9, code="mq_x", name="指标", definition="d", enabled=True, content_hash="h"
    )


_ROUTER = make_asset_router(_METRIC_SPEC)


async def test_patch_foreign_referenced_asset_denied():
    ep = _endpoint(_ROUTER, "PATCH", "/metrics/{id}")
    session = FakeSession(
        results=[FakeResult([_metric_row()]), *_impact({2: {"metric_codes": ["mq_x"]}})]
    )
    with pytest.raises(ScopeDenied):
        await ep(id=9, req=_MetricPatchReq(name="新名"), session=session, principal=_principal(bound=1))
    assert not session.committed


async def test_patch_own_asset_allowed():
    ep = _endpoint(_ROUTER, "PATCH", "/metrics/{id}")
    session = FakeSession(
        results=[FakeResult([_metric_row()]), *_impact({1: {"metric_codes": ["mq_x"]}})]
    )
    out = await ep(id=9, req=_MetricPatchReq(name="新名"), session=session, principal=_principal(bound=1))
    assert out == {"ok": True, "warnings": []}
    assert session.committed


async def test_disable_shared_asset_denied():
    ep = _endpoint(_ROUTER, "POST", "/metrics/{id}/disable")
    session = FakeSession(
        results=[
            FakeResult([_metric_row()]),
            *_impact({1: {"metric_codes": ["mq_x"]}, 2: {"metric_codes": ["mq_x"]}}),
        ]
    )
    with pytest.raises(ScopeDenied):
        await ep(id=9, session=session, principal=_principal(bound=1))


async def test_enable_unreferenced_asset_allowed():
    ep = _endpoint(_ROUTER, "POST", "/metrics/{id}/enable")
    session = FakeSession(results=[FakeResult([_metric_row()]), *_impact({})])
    out = await ep(id=9, session=session, principal=_principal(bound=1))
    assert out == {"ok": True}


async def test_create_fresh_code_allowed_for_scoped():
    ep = _endpoint(_ROUTER, "POST", "/metrics")
    session = FakeSession(results=[FakeResult([]), *_impact({})])
    out = await ep(
        req=_MetricCreateReq(code="mq_new", name="新指标", definition="d"),
        session=session,
        principal=_principal(bound=1),
    )
    assert "id" in out
    assert session.committed


async def test_create_foreign_role_system_prompt_denied():
    class _SpCreateReq(BaseModel):
        code: str
        name: str
        content: str

    spec = AssetCrudSpec(
        prefix="/system-prompts",
        label="系统提示词",
        asset_kind="system_prompt",
        model=SystemPromptDef,
        req_create=_SpCreateReq,
        req_patch=_SpCreateReq,
        code_404="SP_NOT_FOUND",
        code_409="SP_EXISTS",
        detail_fields=("id", "code", "name"),
    )
    ep = _endpoint(make_asset_router(spec), "POST", "/system-prompts")
    # dup 查询空 → RolePack(other) 命中后缀约定 → manifest 反查空 → 影响域 {2} ⊄ {1}。
    session = FakeSession(
        results=[FakeResult([]), FakeResult([_rp(2, "other")]), FakeResult([]), FakeResult([])]
    )
    with pytest.raises(ScopeDenied):
        await ep(
            req=_SpCreateReq(code="other__system_prompt", name="x", content="c"),
            session=session,
            principal=_principal(bound=1),
        )


# ---------------- tables.patch_table ----------------
def _table_row() -> TablesMeta:
    return TablesMeta(
        name="ads_x", schema_name="s", description="d", sensitivity="internal",
        columns_json=[],
    )


async def test_patch_table_foreign_acl_denied():
    manifest = {"table_acl": [{"table_name": "ads_x"}]}
    session = FakeSession(results=[FakeResult([_table_row()]), *_impact({2: manifest})])
    with pytest.raises(ScopeDenied):
        await patch_table(
            name="ads_x",
            req=TableMetaUpdateReq(description="新描述"),
            session=session,
            principal=_principal(bound=1),
        )


async def test_patch_table_own_acl_allowed():
    manifest = {"table_acl": [{"table_name": "ads_x"}]}
    session = FakeSession(results=[FakeResult([_table_row()]), *_impact({1: manifest})])
    out = await patch_table(
        name="ads_x",
        req=TableMetaUpdateReq(description="新描述"),
        session=session,
        principal=_principal(bound=1),
    )
    assert out == {"ok": True}
    assert session.committed


# ---------------- tables 引用展示（active_refs / references） ----------------
async def test_list_tables_active_refs():
    """列表页：表被某个 released 版本的 table_acl 引用 → 该行带 active_refs。"""
    manifest = {"table_acl": [{"table_name": "ads_x"}]}
    rows = FakeResult([_table_row()])
    session = FakeSession(
        # select(TablesMeta) → list_asset_impact 内再取一次表 → 版本 → pin
        results=[rows, FakeResult([_table_row()]), *_impact({1: manifest})]
    )
    out = await list_tables(session=session, _p=_principal())
    assert out[0]["name"] == "ads_x"
    assert out[0]["active_refs"] == [
        {
            "role_pack_code": "rp1",
            "role_pack_name": "RP1",
            "version": "1",
            "released": True,
            "pinned": False,
        }
    ]


async def test_list_tables_no_refs():
    session = FakeSession(
        results=[
            FakeResult([_table_row()]),
            FakeResult([_table_row()]),
            *_impact({1: {"table_acl": [{"table_name": "other"}]}}),
        ]
    )
    out = await list_tables(session=session, _p=_principal())
    assert out[0]["active_refs"] == []


async def test_list_tables_source_enabled(monkeypatch):
    """source_enabled 只在「config 有该段且已停用」时为 False；本地表 / 段缺失（错误要暴露）为 True。"""
    from vangogh.common.config import DataSourceCfg, get_config

    monkeypatch.setattr(
        get_config(), "data_sources",
        {"on": DataSourceCfg(enabled=True), "off": DataSourceCfg(enabled=False)},
    )
    rows = []
    for name, src in [("t_local", None), ("t_on", "on"), ("t_off", "off"), ("t_gone", "gone")]:
        r = _table_row()
        r.name, r.source_code = name, src
        rows.append(r)
    session = FakeSession(results=[FakeResult(rows), FakeResult(rows), *_impact({})])
    out = await list_tables(session=session, _p=_principal())
    assert {r["name"]: r["source_enabled"] for r in out} == {
        "t_local": True, "t_on": True, "t_off": False, "t_gone": True,
    }


async def test_get_table_references():
    """详情页：返回引用本表的生效中角色包版本。"""
    manifest = {"table_acl": [{"table_name": "ads_x"}]}
    session = FakeSession(
        results=[FakeResult([_table_row()]), *_impact({1: manifest})]
    )
    out = await get_table(name="ads_x", session=session, _p=_principal())
    assert out["references"] == [
        {
            "role_pack_code": "rp1",
            "role_pack_name": "RP1",
            "version": "1",
            "status": "released",
        }
    ]


# ---------------- 路由签名：注解必须能解析成真实类型 ----------------
# 直接调 endpoint 的用例测不出签名解析问题：曾因 _asset_crud 模块级 future annotations，
# 闭包变量注解 ``req: spec.req_create`` 解析不出来，FastAPI 把请求体当成 query 参数，
# 后台新建 / 编辑内容资产全部 422。工厂式路由任何模块都可能复发，所以对两个 app 的全部路由兜底。
def test_all_route_annotations_resolve():
    from typing import ForwardRef

    from fastapi.dependencies.utils import get_typed_signature
    from fastapi.routing import APIRoute

    from vangogh.admin.server import app as admin_app
    from vangogh.gateway.server import app as gateway_app

    unresolved = [
        (r.path, p.name, p.annotation)
        for app in (admin_app, gateway_app)
        for r in app.routes
        if isinstance(r, APIRoute)
        for p in get_typed_signature(r.endpoint).parameters.values()
        if isinstance(p.annotation, (str, ForwardRef))
    ]
    assert unresolved == []


# ---------------- tables 下线 / 恢复 ----------------
async def test_list_tables_archived_filter():
    """默认只取在用表，archived=True 只取已下线表；返回体带 enabled。"""
    row = _table_row()
    row.enabled = False
    session = FakeSession(results=[FakeResult([row]), FakeResult([row]), *_impact({})])
    out = await list_tables(archived=True, session=session, _p=_principal())
    assert out[0]["enabled"] is False
    assert str(session.statements[0].whereclause) == "vangogh_tables_meta.enabled IS false"

    session = FakeSession(results=[FakeResult([]), FakeResult([]), *_impact({})])
    await list_tables(archived=None, session=session, _p=_principal())
    assert str(session.statements[0].whereclause) == "vangogh_tables_meta.enabled IS true"


async def test_disable_table_unreferenced_ok():
    row = _table_row()
    # get → (scope 全量视角不查库) → 生效版本反查（版本 + pin）→ 数据应用授权
    session = FakeSession(results=[FakeResult([row]), *_impact({}), FakeResult([])])
    out = await disable_table(name="ads_x", session=session, principal=_principal())
    assert out == {"ok": True}
    assert row.enabled is False
    assert session.committed


async def test_disable_table_referenced_by_role_pack_conflict():
    row = _table_row()
    manifest = {"table_acl": [{"table_name": "ads_x"}]}
    session = FakeSession(results=[FakeResult([row]), *_impact({1: manifest}), FakeResult([])])
    with pytest.raises(VangoghError) as ei:
        await disable_table(name="ads_x", session=session, principal=_principal())
    assert ei.value.code == "TABLE_IN_USE" and ei.value.http_status == 409
    assert ei.value.details["role_packs"][0]["role_pack_code"] == "rp1"
    assert row.enabled is not False
    assert not session.committed


async def test_disable_table_referenced_by_data_app_conflict():
    row = _table_row()
    session = FakeSession(
        results=[FakeResult([row]), *_impact({}), FakeResult([("app_a", "应用A")])]
    )
    with pytest.raises(VangoghError) as ei:
        await disable_table(name="ads_x", session=session, principal=_principal())
    assert ei.value.details["data_apps"] == [{"code": "app_a", "name": "应用A"}]
    assert not session.committed


async def test_disable_table_scoped_foreign_denied():
    manifest = {"table_acl": [{"table_name": "ads_x"}]}
    session = FakeSession(results=[FakeResult([_table_row()]), *_impact({2: manifest})])
    with pytest.raises(ScopeDenied):
        await disable_table(name="ads_x", session=session, principal=_principal(bound=1))


async def test_enable_table_ok():
    row = _table_row()
    row.enabled = False
    session = FakeSession(results=[FakeResult([row])])
    out = await enable_table(name="ads_x", session=session, principal=_principal())
    assert out == {"ok": True}
    assert row.enabled is True


# ---------------- 读收敛：他人专属系统提示词 ----------------
class _SpReq(BaseModel):
    code: str | None = None
    name: str | None = None
    content: str | None = None


_SP_ROUTER = make_asset_router(
    AssetCrudSpec(
        prefix="/system-prompts",
        label="系统提示词",
        asset_kind="system_prompt",
        model=SystemPromptDef,
        req_create=_SpReq,
        req_patch=_SpReq,
        code_404="SYSTEM_PROMPT_NOT_FOUND",
        code_409="SYSTEM_PROMPT_EXISTS",
        detail_fields=("id", "code", "name"),
    )
)


def _sp(id: int, code: str) -> SystemPromptDef:
    return SystemPromptDef(id=id, code=code, name=code, content="c", enabled=True, content_hash="h")


async def test_list_system_prompts_hides_foreign_role_prompt():
    ep = _endpoint(_SP_ROUTER, "GET", "/system-prompts")
    rows = [
        _sp(1, "a__system_prompt"),
        _sp(2, "b__system_prompt"),
        _sp(3, "__platform_global__system_prompt"),
    ]
    session = FakeSession(results=[FakeResult(rows), FakeResult(["a"])])
    out = await ep(archived=None, session=session, principal=_principal(bound=1))
    assert [r["code"] for r in out] == ["a__system_prompt", "__platform_global__system_prompt"]


async def test_get_foreign_role_prompt_is_404_for_scoped():
    ep = _endpoint(_SP_ROUTER, "GET", "/system-prompts/{id}")
    session = FakeSession(results=[FakeResult([_sp(2, "b__system_prompt")]), FakeResult(["a"])])
    with pytest.raises(VangoghError) as ei:
        await ep(id=2, session=session, principal=_principal(bound=1))
    assert ei.value.http_status == 404


async def test_list_system_prompts_unscoped_sees_all():
    ep = _endpoint(_SP_ROUTER, "GET", "/system-prompts")
    rows = [_sp(1, "a__system_prompt"), _sp(2, "b__system_prompt")]
    session = FakeSession(results=[FakeResult(rows)])
    out = await ep(archived=None, session=session, principal=_principal())
    assert len(out) == 2
