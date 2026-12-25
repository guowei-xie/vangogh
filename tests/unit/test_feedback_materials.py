from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from vangogh.admin.auth import AdminPrincipal
from vangogh.admin.routes.feedback import accept_feedback
from vangogh.admin.routes.feedback_materials import propose_feedback_material
from vangogh.admin.schemas import FeedbackActionReq, FeedbackMaterialProposeReq
from vangogh.admin.services import feedback_material_svc
from vangogh.common.errors import VangoghError
from vangogh.common.models import AuditLog, ChangeProposal, Feedback, FeedbackMaterial
from vangogh.common.permissions import PERMISSION_CODES


def _principal(username: str = "ops-agent") -> AdminPrincipal:
    return AdminPrincipal(
        username=username,
        display_name=username,
        is_super=True,
        permission_codes=PERMISSION_CODES,
        source="db",
        user_id=1,
    )


def _scalar_result(value):
    r = MagicMock()
    r.scalar_one_or_none.return_value = value
    r.scalars.return_value.first.return_value = value
    return r


def _scalars_all_result(values: list):
    r = MagicMock()
    r.scalars.return_value.all.return_value = values
    return r


def _feedback() -> Feedback:
    return Feedback(
        id=7,
        batch_id="batch-7",
        role_pack_id=1,
        status="new",
        candidates_json=[
            {
                "id": "C1",
                "category": "metric",
                "target_kind": "metric",
                "target_code": "repurchase_rate",
                "summary": "修订复购率",
                "diff_or_new": "+ definition",
            }
        ],
        session_scenario="用户在做复购分析，发现复购率口径不准。",
        expected_outcome="角色包内修订复购率定义；下次提问直接命中。",
    )


def _material(status: str = "available") -> FeedbackMaterial:
    return FeedbackMaterial(
        id=11,
        source_feedback_id=7,
        batch_id="batch-7",
        role_pack_id=1,
        candidates_json=_feedback().candidates_json,
        status=status,
        consume_count=0,
        created_at=datetime(2026, 5, 20, 10, 0, 0),
        updated_at=datetime(2026, 5, 20, 10, 0, 0),
    )


async def test_create_from_feedback_is_idempotent_for_existing_material():
    existing = _material()
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar_result(existing))

    material, created = await feedback_material_svc.create_from_feedback(
        session, _feedback()
    )

    assert material is existing
    assert created is False
    session.add.assert_not_called()


async def test_create_from_feedback_query_filters_available_only():
    """既有素材查询只看 available：consumed/archived（退回重审后）不阻止新建。"""
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar_result(None))
    session.add = MagicMock()
    session.flush = AsyncMock()

    _, created = await feedback_material_svc.create_from_feedback(session, _feedback())

    assert created is True
    stmt = str(session.execute.call_args.args[0])
    assert "status" in stmt  # where 含 status = 'available' 过滤


async def test_create_from_feedback_creates_batch_level_material():
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar_result(None))
    session.add = MagicMock()

    async def _flush():
        added = session.add.call_args.args[0]
        added.id = 12

    session.flush = AsyncMock(side_effect=_flush)

    material, created = await feedback_material_svc.create_from_feedback(
        session, _feedback()
    )

    assert created is True
    assert material.id == 12
    assert material.source_feedback_id == 7
    assert material.status == "available"
    assert len(material.candidates_json) == 1
    assert material.session_scenario == "用户在做复购分析，发现复购率口径不准。"
    assert material.expected_outcome == "角色包内修订复购率定义；下次提问直接命中。"


async def test_create_from_feedback_with_accepted_subset():
    """逐条采纳时素材只含被采纳候选（None 沿用整批的行为由上一用例覆盖）。"""
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar_result(None))
    session.add = MagicMock()
    session.flush = AsyncMock()

    subset = [{"id": "C9", "category": "metric", "summary": "被采纳的那条"}]
    material, created = await feedback_material_svc.create_from_feedback(
        session, _feedback(), candidates=subset
    )

    assert created is True
    assert material.candidates_json == subset


async def test_create_from_feedback_reuse_overwrites_candidates_with_this_decision():
    """素材 restore 回 available 后再次采纳：复用素材，但候选必须换成本轮决策（含审批人修正）。"""
    existing = _material()
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar_result(existing))

    revised = [{"id": "C9", "summary": "修订版", "reviewer_edited": True}]
    material, created = await feedback_material_svc.create_from_feedback(
        session, _feedback(), candidates=revised
    )

    assert material is existing
    assert created is False
    assert material.candidates_json == revised
    session.add.assert_not_called()


async def test_create_from_feedback_reuse_without_subset_keeps_candidates():
    existing = _material()
    before = list(existing.candidates_json)
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar_result(existing))

    material, _ = await feedback_material_svc.create_from_feedback(session, _feedback())

    assert material.candidates_json == before


async def test_list_materials_default_excludes_archived_and_filters_target_kind():
    available = _material("available")
    consumed = _material("consumed")
    consumed.id = 12
    consumed.candidates_json = [{"id": "C2", "category": "sql_template"}]
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalars_all_result([available, consumed]))

    rows = await feedback_material_svc.list_materials(
        session, target_kind="metric", limit=20
    )

    assert [r["id"] for r in rows] == [11]
    assert rows[0]["target_kinds"] == ["metric"]


async def test_propose_from_material_marks_consumed_without_archiving(monkeypatch):
    material = _material("available")
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar_result(material))
    session.commit = AsyncMock()

    async def fake_create_proposal(*args, **kwargs):
        assert kwargs["source_material_id"] == 11
        assert kwargs["commit"] is False
        return SimpleNamespace(id=99)

    async def fake_add_revision(*args, **kwargs):
        assert kwargs["proposal_id"] == 99
        assert kwargs["source"] == "agent"
        assert kwargs["commit"] is False
        return SimpleNamespace(id=100)

    monkeypatch.setattr(
        feedback_material_svc.change_proposal_svc,
        "create_proposal",
        fake_create_proposal,
    )
    monkeypatch.setattr(
        feedback_material_svc.change_proposal_svc,
        "add_revision",
        fake_add_revision,
    )

    result = await feedback_material_svc.propose_from_material(
        session,
        material_id=11,
        target_kind="metric",
        target_code="repurchase_rate",
        kind="update",
        payload={"name": "复购率", "definition": "新定义"},
        agent_label="agent",
        created_by="agent",
    )

    assert result["proposal_id"] == 99
    assert result["revision_id"] == 100
    assert material.status == "consumed"
    assert material.consume_count == 1
    assert material.last_proposal_id == 99
    assert material.archived_at is None


async def test_archived_material_cannot_be_consumed():
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalar_result(_material("archived")))

    with pytest.raises(VangoghError) as ei:
        await feedback_material_svc.propose_from_material(
            session,
            material_id=11,
            target_kind="metric",
            target_code="repurchase_rate",
            kind="update",
            payload={"name": "复购率", "definition": "新定义"},
            agent_label="agent",
            created_by="agent",
        )

    assert ei.value.code == "FM_ARCHIVED"


async def test_propose_feedback_material_route_passes_request(monkeypatch):
    session = AsyncMock()
    req = FeedbackMaterialProposeReq(
        target_kind="metric",
        target_code="repurchase_rate",
        kind="update",
        payload={"name": "复购率", "definition": "新定义"},
        rationale="基于素材池修订复购率",
        model_name="gpt-test",
    )

    async def fake_propose_from_material(*args, **kwargs):
        assert args == (session,)
        assert kwargs == {
            "material_id": 11,
            "target_kind": "metric",
            "target_code": "repurchase_rate",
            "kind": "update",
            "payload": {"name": "复购率", "definition": "新定义"},
            "agent_label": "ops-agent",
            # 后台入口下两者同值，但走各自的参数：agent_label 落 revision.author，
            # created_by 落 proposal 本身。
            "created_by": "ops-agent",
            "model_name": "gpt-test",
            "rationale": "基于素材池修订复购率",
            # 超管 principal 数据域为全量。
            "scope_role_pack_id": None,
        }
        return {
            "proposal_id": 99,
            "revision_id": 100,
            "material_status": "consumed",
            "consume_count": 1,
        }

    monkeypatch.setattr(
        feedback_material_svc,
        "propose_from_material",
        fake_propose_from_material,
    )

    result = await propose_feedback_material(11, req, session, _principal("ops-agent"))

    assert result == {
        "proposal_id": 99,
        "revision_id": 100,
        "material_status": "consumed",
        "consume_count": 1,
    }


async def test_accept_feedback_creates_material_not_proposal():
    feedback = _feedback()
    feedback.token_hash = "token"
    feedback.user_label = "tester"
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            _scalar_result(feedback),
            _scalar_result(None),
        ]
    )
    session.add = MagicMock()

    async def _flush():
        for call in session.add.call_args_list:
            obj = call.args[0]
            if isinstance(obj, FeedbackMaterial):
                obj.id = 20

    session.flush = AsyncMock(side_effect=_flush)
    session.commit = AsyncMock()

    result = await accept_feedback(
        7,
        FeedbackActionReq(reason="有效素材"),
        session,
        _principal("ops"),
    )

    added = [call.args[0] for call in session.add.call_args_list]
    assert result == {
        "ok": True,
        "material_id": 20,
        "material_status": "available",
        "created": True,
    }
    assert feedback.status == "accepted"
    assert any(isinstance(obj, FeedbackMaterial) for obj in added)
    assert any(isinstance(obj, AuditLog) for obj in added)
    assert not any(isinstance(obj, ChangeProposal) for obj in added)


async def test_list_materials_exposes_and_filters_reviewer_revision():
    """运营 skill 靠列表的 reviewer_* 字段发现经审批人修正的素材，并可只看这类。"""
    plain = _material("available")
    revised = _material("available")
    revised.id = 12
    revised.candidates_json = [
        {"id": "C1", "category": "metric", "summary": "修订版", "reviewer_edited": True,
         "original": {"summary": "原稿"}},
        {"id": "C2", "category": "metric", "summary": "s"},
    ]
    noted = _material("available")
    noted.id = 13
    noted.candidates_json = [{"id": "C3", "category": "metric", "reviewer_note": "补充"}]
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_scalars_all_result([plain, revised, noted]))

    rows = await feedback_material_svc.list_materials(session)
    by_id = {r["id"]: r for r in rows}
    assert by_id[11]["reviewer_revised_count"] == 0 and by_id[11]["has_reviewer_note"] is False
    assert by_id[12]["reviewer_revised_count"] == 1 and by_id[12]["has_reviewer_note"] is False
    assert by_id[13]["reviewer_revised_count"] == 0 and by_id[13]["has_reviewer_note"] is True

    only = await feedback_material_svc.list_materials(session, reviewer_revised=True)
    assert sorted(r["id"] for r in only) == [12, 13]
    rest = await feedback_material_svc.list_materials(session, reviewer_revised=False)
    assert [r["id"] for r in rest] == [11]
