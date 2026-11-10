"""写动作影响域解析与门槛校验（scope_svc）。

规则：scope=None（超管/未绑定）零查询放行；参与门槛允许共享资产、拒绝无关目标；
落地门槛要求影响域 ⊆ {绑定角色}；全局资产（system_agent / 平台全局提示词）一律拒。
"""
from __future__ import annotations

import pytest

from vangogh.admin.services import scope_svc
from vangogh.common.errors import ScopeDenied
from vangogh.common.models import RolePack, RolePackVersion

from .fake_db import FakeResult, FakeSession


def _rp(id: int, code: str) -> RolePack:
    return RolePack(id=id, code=code, name=code.upper(), status="active")


def _version(
    role_pack_id: int,
    manifest: dict,
    status: str = "released",
    version: str = "1",
) -> RolePackVersion:
    return RolePackVersion(
        role_pack_id=role_pack_id,
        version=version,
        manifest_json=manifest,
        status=status,
    )


def _impact_results(pairs, pinned=()):
    """impact 反查的两次查询结果：(version, role_pack) 元组列表 + pinned 集合行。"""
    return [FakeResult(pairs), FakeResult(pinned)]


# ---------------- 影响域解析 ----------------
async def test_resolve_metric_released_reference_hit():
    pairs = [(_version(1, {"metric_codes": ["mq_x"]}), _rp(1, "a"))]
    session = FakeSession(results=_impact_results(pairs))
    scope = await scope_svc.resolve_affected_role_packs(session, "metric", "mq_x")
    assert scope.role_pack_ids == {1}
    assert not scope.globally_scoped
    assert scope.role_packs[0]["code"] == "a"


async def test_resolve_draft_only_reference_is_empty():
    pairs = [(_version(1, {"metric_codes": ["mq_x"]}, status="draft"), _rp(1, "a"))]
    session = FakeSession(results=_impact_results(pairs))
    scope = await scope_svc.resolve_affected_role_packs(session, "metric", "mq_x")
    assert scope.role_pack_ids == set()


async def test_resolve_pinned_draft_counts_as_active():
    pairs = [(_version(1, {"metric_codes": ["mq_x"]}, status="draft"), _rp(1, "a"))]
    session = FakeSession(results=_impact_results(pairs, pinned=[(1, "1")]))
    scope = await scope_svc.resolve_affected_role_packs(session, "metric", "mq_x")
    assert scope.role_pack_ids == {1}


async def test_resolve_sql_template_via_manifest_items():
    pairs = [(_version(2, {"sql_templates": [{"id": "sql_x"}]}), _rp(2, "b"))]
    session = FakeSession(results=_impact_results(pairs))
    scope = await scope_svc.resolve_affected_role_packs(session, "sql_template", "sql_x")
    assert scope.role_pack_ids == {2}


async def test_resolve_table_doc_via_table_acl():
    manifest = {"table_acl": [{"table_name": "ads_x", "allowed_columns": ["a"]}]}
    pairs = [(_version(3, manifest), _rp(3, "c"))]
    session = FakeSession(results=_impact_results(pairs))
    scope = await scope_svc.resolve_affected_role_packs(session, "table_doc", "ads_x")
    assert scope.role_pack_ids == {3}


async def test_resolve_system_prompt_suffix_hits_role_pack_without_release():
    # 角色包已建但尚无 released 版本：code 约定兜底，manifest 反查为空。
    session = FakeSession(
        results=[FakeResult([_rp(4, "ops")]), *_impact_results([])]
    )
    scope = await scope_svc.resolve_affected_role_packs(
        session, "system_prompt", "ops__system_prompt"
    )
    assert scope.role_pack_ids == {4}


async def test_resolve_system_prompt_union_of_suffix_and_manifest():
    pairs = [(_version(5, {"system_prompt_code": "ops__system_prompt"}), _rp(5, "other"))]
    session = FakeSession(
        results=[FakeResult([_rp(4, "ops")]), *_impact_results(pairs)]
    )
    scope = await scope_svc.resolve_affected_role_packs(
        session, "system_prompt", "ops__system_prompt"
    )
    assert scope.role_pack_ids == {4, 5}


async def test_resolve_global_system_prompt_is_globally_scoped():
    session = FakeSession()
    scope = await scope_svc.resolve_affected_role_packs(
        session, "system_prompt", "__platform_global__system_prompt"
    )
    assert scope.globally_scoped
    # 全局判定先于后缀约定与 manifest 反查，不产生任何查询。
    assert session.statements == []


async def test_resolve_role_pack_kinds_map_to_single_pack():
    for kind in ("role_pack_version", "role_pack_meta"):
        session = FakeSession(results=[FakeResult([_rp(6, "ops")])])
        scope = await scope_svc.resolve_affected_role_packs(session, kind, "ops")
        assert scope.role_pack_ids == {6}


async def test_resolve_unknown_role_pack_code_is_empty():
    session = FakeSession(results=[FakeResult([])])
    scope = await scope_svc.resolve_affected_role_packs(
        session, "role_pack_version", "ghost"
    )
    assert scope.role_pack_ids == set()
    assert not scope.globally_scoped


async def test_resolve_system_agent_is_globally_scoped():
    session = FakeSession()
    scope = await scope_svc.resolve_affected_role_packs(session, "system_agent", "x")
    assert scope.globally_scoped
    assert session.statements == []


async def test_resolve_unknown_kind_treated_as_global():
    # 未知 kind 宁可误拒不可静默放行。
    session = FakeSession()
    scope = await scope_svc.resolve_affected_role_packs(session, "mystery", "x")
    assert scope.globally_scoped


# ---------------- 参与 / 落地门槛 ----------------
async def test_checks_scope_none_short_circuits_without_query():
    session = FakeSession()
    await scope_svc.ensure_can_participate(
        session, target_kind="metric", target_code="mq_x", scope_role_pack_id=None
    )
    await scope_svc.ensure_can_land(
        session, target_kind="metric", target_code="mq_x", scope_role_pack_id=None
    )
    assert session.statements == []


async def test_participate_empty_affected_passes():
    session = FakeSession(results=_impact_results([]))
    await scope_svc.ensure_can_participate(
        session, target_kind="metric", target_code="mq_new", scope_role_pack_id=1
    )


async def test_participate_shared_asset_including_own_passes():
    pairs = [
        (_version(1, {"metric_codes": ["mq_x"]}), _rp(1, "a")),
        (_version(2, {"metric_codes": ["mq_x"]}), _rp(2, "b")),
    ]
    session = FakeSession(results=_impact_results(pairs))
    await scope_svc.ensure_can_participate(
        session, target_kind="metric", target_code="mq_x", scope_role_pack_id=1
    )


async def test_participate_foreign_only_asset_denied():
    pairs = [(_version(2, {"metric_codes": ["mq_x"]}), _rp(2, "b"))]
    session = FakeSession(results=_impact_results(pairs))
    with pytest.raises(ScopeDenied) as ei:
        await scope_svc.ensure_can_participate(
            session, target_kind="metric", target_code="mq_x", scope_role_pack_id=1
        )
    assert ei.value.details["reason"] == "participate"
    assert ei.value.details["affected_role_packs"] == [{"code": "b", "name": "B"}]


async def test_land_own_only_passes():
    pairs = [(_version(1, {"metric_codes": ["mq_x"]}), _rp(1, "a"))]
    session = FakeSession(results=_impact_results(pairs))
    await scope_svc.ensure_can_land(
        session, target_kind="metric", target_code="mq_x", scope_role_pack_id=1
    )


async def test_land_empty_affected_passes():
    session = FakeSession(results=_impact_results([]))
    await scope_svc.ensure_can_land(
        session, target_kind="metric", target_code="mq_new", scope_role_pack_id=1
    )


async def test_land_shared_asset_denied_with_affected_list():
    pairs = [
        (_version(1, {"metric_codes": ["mq_x"]}), _rp(1, "a")),
        (_version(2, {"metric_codes": ["mq_x"]}), _rp(2, "b")),
    ]
    session = FakeSession(results=_impact_results(pairs))
    with pytest.raises(ScopeDenied) as ei:
        await scope_svc.ensure_can_land(
            session, target_kind="metric", target_code="mq_x", scope_role_pack_id=1
        )
    assert ei.value.details["reason"] == "land"
    codes = {rp["code"] for rp in ei.value.details["affected_role_packs"]}
    assert codes == {"a", "b"}


async def test_global_asset_denied_on_both_gates():
    for gate in (scope_svc.ensure_can_participate, scope_svc.ensure_can_land):
        with pytest.raises(ScopeDenied) as ei:
            await gate(
                FakeSession(),
                target_kind="system_agent",
                target_code="drafter",
                scope_role_pack_id=1,
            )
        assert ei.value.details["reason"] == "global_asset"


def test_scope_denied_error_shape():
    err = ScopeDenied(
        target_kind="metric",
        target_code="mq_x",
        affected_role_packs=[{"id": 2, "code": "b", "name": "B"}],
        reason="land",
    )
    out = err.to_dict()
    assert out["code"] == "SCOPE_DENIED"
    assert err.http_status == 403
    assert out["details"]["affected_role_packs"] == [{"code": "b", "name": "B"}]
    assert out["details"]["reason"] == "land"
    assert "hint" in out["details"]
