"""提案链路的角色域收敛：create/revision/select 走参与门槛，apply/reject 走落地门槛。

scope_role_pack_id 默认 None（超管/未绑定/内部调用）保持既有行为；
错误优先级：存在性 404/409 先于 SCOPE_DENIED 403。
"""
from __future__ import annotations

import pytest

from vangogh.admin.services import change_proposal_svc, feedback_material_svc
from vangogh.common.errors import ScopeDenied, VangoghError
from vangogh.common.models import (
    ChangeProposal,
    ChangeProposalRevision,
    FeedbackMaterial,
    MetricDef,
    RolePack,
    RolePackVersion,
)

from .fake_db import FakeResult, FakeSession


def _rp(id: int, code: str) -> RolePack:
    return RolePack(id=id, code=code, name=code.upper(), status="active")


def _version(role_pack_id: int, codes: list[str]) -> RolePackVersion:
    return RolePackVersion(
        role_pack_id=role_pack_id,
        version="1",
        manifest_json={"metric_codes": codes},
        status="released",
    )


def _metric(code: str = "mq_x") -> MetricDef:
    return MetricDef(
        id=9, code=code, name="指标", definition="d", enabled=True, content_hash="h"
    )


def _proposal(status: str = "draft", kind: str = "update") -> ChangeProposal:
    return ChangeProposal(
        id=1, target_kind="metric", target_code="mq_x", kind=kind, status=status
    )


def _revision(source: str = "agent") -> ChangeProposalRevision:
    return ChangeProposalRevision(
        id=2,
        proposal_id=1,
        source=source,
        payload={"name": "指标", "definition": "d"},
    )


def _impact(pack_pairs):
    """(role_pack_id, code) 列表 → impact 反查的 versions/pinned 两个结果。"""
    pairs = [(_version(pid, ["mq_x"]), _rp(pid, code)) for pid, code in pack_pairs]
    return [FakeResult(pairs), FakeResult([])]


# ---------------- create_proposal ----------------
async def test_create_proposal_foreign_asset_denied():
    session = FakeSession(
        results=[FakeResult([_metric()]), *_impact([(2, "b")])]
    )
    with pytest.raises(ScopeDenied):
        await change_proposal_svc.create_proposal(
            session, "metric", "mq_x", "update", scope_role_pack_id=1, created_by=None
        )
    assert not session.committed


async def test_create_proposal_shared_asset_allowed():
    session = FakeSession(
        results=[FakeResult([_metric()]), *_impact([(1, "a"), (2, "b")])]
    )
    proposal = await change_proposal_svc.create_proposal(
        session, "metric", "mq_x", "update", scope_role_pack_id=1, created_by=None
    )
    assert proposal in session.added
    assert session.committed


async def test_create_proposal_new_fresh_code_allowed_for_scoped():
    session = FakeSession(results=[FakeResult([]), *_impact([])])
    proposal = await change_proposal_svc.create_proposal(
        session, "metric", "mq_new", "new", scope_role_pack_id=1, created_by=None
    )
    assert proposal in session.added


async def test_create_proposal_not_found_takes_priority_over_scope():
    session = FakeSession(results=[FakeResult([])])
    with pytest.raises(VangoghError) as ei:
        await change_proposal_svc.create_proposal(
            session, "metric", "mq_ghost", "update", scope_role_pack_id=1, created_by=None
        )
    assert ei.value.code == "CP_TARGET_NOT_FOUND"
    assert ei.value.http_status == 404


async def test_create_proposal_default_scope_none_skips_check():
    session = FakeSession(results=[FakeResult([_metric()])])
    await change_proposal_svc.create_proposal(
        session, "metric", "mq_x", "update", created_by=None
    )
    # 只有资产存在性一次查询，无影响域反查（回归保护）。
    assert len(session.statements) == 1


# ---------------- add_revision / select_revision ----------------
async def test_add_revision_foreign_asset_denied():
    session = FakeSession(
        results=[FakeResult([_proposal()]), *_impact([(2, "b")])]
    )
    with pytest.raises(ScopeDenied):
        await change_proposal_svc.add_revision(
            session,
            proposal_id=1,
            source="agent",
            author="ops",
            payload={"name": "指标", "definition": "d"},
            scope_role_pack_id=1,
        )


async def test_add_revision_shared_asset_allowed():
    session = FakeSession(
        results=[FakeResult([_proposal()]), *_impact([(1, "a"), (2, "b")])]
    )
    revision = await change_proposal_svc.add_revision(
        session,
        proposal_id=1,
        source="agent",
        author="ops",
        payload={"name": "指标", "definition": "d"},
        scope_role_pack_id=1,
    )
    assert revision in session.added


async def test_select_revision_shared_asset_allowed():
    session = FakeSession(
        results=[
            FakeResult([_proposal(status="proposed")]),
            FakeResult([_revision()]),
            *_impact([(1, "a"), (2, "b")]),
        ]
    )
    await change_proposal_svc.select_revision(session, 1, 2, scope_role_pack_id=1)
    assert session.committed


async def test_select_revision_foreign_asset_denied():
    session = FakeSession(
        results=[
            FakeResult([_proposal(status="proposed")]),
            FakeResult([_revision()]),
            *_impact([(2, "b")]),
        ]
    )
    with pytest.raises(ScopeDenied):
        await change_proposal_svc.select_revision(session, 1, 2, scope_role_pack_id=1)


# ---------------- apply / reject（落地门槛） ----------------
async def test_apply_shared_asset_denied_for_scoped():
    session = FakeSession(
        results=[
            FakeResult([_proposal(status="proposed")]),
            FakeResult([_revision()]),
            *_impact([(1, "a"), (2, "b")]),
        ]
    )
    with pytest.raises(ScopeDenied) as ei:
        await change_proposal_svc.apply_proposal(
            session, 1, 2, "ops", scope_role_pack_id=1
        )
    assert ei.value.details["reason"] == "land"
    assert not session.committed


async def test_apply_own_asset_allowed_for_scoped():
    proposal = _proposal(status="proposed")
    session = FakeSession(
        results=[
            FakeResult([proposal]),
            FakeResult([_revision()]),
            *_impact([(1, "a")]),
            FakeResult([_metric()]),  # _write_normal_asset 的行加载
        ]
    )
    await change_proposal_svc.apply_proposal(session, 1, 2, "ops", scope_role_pack_id=1)
    assert proposal.status == "merged"
    assert session.committed


async def test_apply_proposal_not_found_takes_priority_over_scope():
    session = FakeSession(results=[FakeResult([])])
    with pytest.raises(VangoghError) as ei:
        await change_proposal_svc.apply_proposal(
            session, 99, 2, "ops", scope_role_pack_id=1
        )
    assert ei.value.code == "CP_NOT_FOUND"


async def test_reject_foreign_asset_denied_for_scoped():
    session = FakeSession(
        results=[FakeResult([_proposal(status="proposed")]), *_impact([(2, "b")])]
    )
    with pytest.raises(ScopeDenied):
        await change_proposal_svc.reject_proposal(
            session, 1, "ops", scope_role_pack_id=1
        )


async def test_reject_own_asset_allowed_for_scoped():
    proposal = _proposal(status="proposed")
    session = FakeSession(results=[FakeResult([proposal]), *_impact([(1, "a")])])
    await change_proposal_svc.reject_proposal(session, 1, "ops", scope_role_pack_id=1)
    assert proposal.status == "rejected"


# ---------------- get_proposal 附带影响域 ----------------
async def test_get_proposal_includes_affected_role_packs():
    session = FakeSession(
        results=[
            FakeResult([_proposal(status="proposed")]),
            FakeResult([]),  # revisions
            *_impact([(1, "a"), (2, "b")]),
        ]
    )
    out = await change_proposal_svc.get_proposal(session, 1)
    assert {rp["code"] for rp in out["affected_role_packs"]} == {"a", "b"}
    assert out["globally_scoped"] is False


# ---------------- 素材→提案透传 ----------------
async def test_propose_from_material_foreign_target_denied():
    material = FeedbackMaterial(
        id=11,
        source_feedback_id=7,
        batch_id="b",
        role_pack_id=1,
        candidates_json=[],
        status="available",
        consume_count=0,
    )
    # 素材本身在域内（role_pack_id=1），但 target 只被角色包 2 引用。
    session = FakeSession(
        results=[
            FakeResult([material]),
            FakeResult([_metric()]),
            *_impact([(2, "b")]),
        ]
    )
    with pytest.raises(ScopeDenied):
        await feedback_material_svc.propose_from_material(
            session,
            material_id=11,
            target_kind="metric",
            target_code="mq_x",
            kind="update",
            payload={"name": "指标", "definition": "d"},
            agent_label="agent",
            created_by="agent",
            scope_role_pack_id=1,
        )
    assert not session.committed


# ---------------- 读收敛：列表 / 详情只给与本角色有关的提案 ----------------
async def test_get_proposal_foreign_is_404_for_scoped():
    session = FakeSession(
        results=[FakeResult([_proposal(status="proposed")]), *_impact([(2, "b")])]
    )
    with pytest.raises(VangoghError) as ei:
        await change_proposal_svc.get_proposal(
            session, 1, scope_role_pack_id=1, viewer="ops"
        )
    assert ei.value.code == "CP_NOT_FOUND"


async def test_list_proposals_filters_foreign_for_scoped():
    own = ChangeProposal(
        id=1, target_kind="metric", target_code="mq_own", kind="update", status="proposed"
    )
    foreign = ChangeProposal(
        id=2, target_kind="metric", target_code="mq_x", kind="update", status="proposed"
    )
    own_pairs = [(_version(1, ["mq_own"]), _rp(1, "a"))]
    session = FakeSession(
        results=[
            FakeResult([own, foreign]),
            FakeResult(own_pairs), FakeResult([]),  # mq_own 的影响域
            *_impact([(2, "b")]),  # mq_x 的影响域
        ]
    )
    # _version 的 manifest 只含传入的 codes，own_pairs 需要覆盖 mq_own
    own_pairs[0][0].manifest_json = {"metric_codes": ["mq_own"]}
    rows = await change_proposal_svc.list_proposals(
        session, scope_role_pack_id=1, viewer="ops"
    )
    assert [r["id"] for r in rows] == [1]


async def test_list_proposals_unscoped_runs_no_scope_query():
    session = FakeSession(results=[FakeResult([])])
    assert await change_proposal_svc.list_proposals(session) == []
    assert len(session.statements) == 1


# ---------------- 角色包版本提案：apply 不得扩大表范围 ----------------
def _rpv_payload(tables: list[str]) -> dict:
    return {
        "version": "2026.12.16.1",
        "system_prompt_code": "a__system_prompt",
        "table_acl": [{"table_name": t} for t in tables],
    }


async def test_apply_role_pack_version_expanding_acl_denied():
    proposal = ChangeProposal(
        id=1, target_kind="role_pack_version", target_code="a", kind="new", status="proposed"
    )
    revision = ChangeProposalRevision(
        id=2, proposal_id=1, source="agent", payload=_rpv_payload(["t1", "t_new"])
    )
    session = FakeSession(
        results=[
            FakeResult([proposal]),
            FakeResult([revision]),
            FakeResult([_rp(1, "a")]),  # 影响域 = 角色包自身
            FakeResult([{"table_acl": [{"table_name": "t1"}]}]),  # 已发布版本基线
        ]
    )
    with pytest.raises(ScopeDenied) as ei:
        await change_proposal_svc.apply_proposal(
            session, 1, 2, "ops", scope_role_pack_id=1
        )
    assert ei.value.details["reason"] == "acl_expand"
    assert ei.value.details["added_tables"] == ["t_new"]
    assert not session.committed
