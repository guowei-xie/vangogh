"""feedback 路由：resolve 端点透传与序列化派生字段。"""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from vangogh.admin.auth import AdminPrincipal
from vangogh.admin.routes import feedback as feedback_routes
from vangogh.admin.schemas import (
    CandidateDecisionReq,
    FeedbackActionReq,
    FeedbackResolveReq,
)
from vangogh.admin.services import feedback_approval_svc
from vangogh.admin.services.feedback_approval_svc import ApprovalOutcome, RevertOutcome
from vangogh.common.errors import VangoghError
from vangogh.common.models import Feedback
from vangogh.common.permissions import PERMISSION_CODES


def _principal(*, bound: int | None = None) -> AdminPrincipal:
    return AdminPrincipal(
        username="ops",
        display_name="ops",
        is_super=False,
        permission_codes=PERMISSION_CODES,
        source="token",
        user_id=1,
        bound_role_pack_id=bound,
    )


def _feedback(status="accepted", decisions=None, n=3):
    fb = Feedback(
        id=5,
        role_pack_id=7,
        status=status,
        candidates_json=[{"id": f"c{i}"} for i in range(n)],
    )
    fb.candidate_decisions_json = decisions
    return fb


def _req(*values):
    return FeedbackResolveReq(
        decisions=[CandidateDecisionReq(decision=v) for v in values]
    )


async def test_resolve_route_passes_scope_and_serializes(monkeypatch):
    fb = _feedback(
        decisions=[
            {"index": 0, "decision": "accept"},
            {"index": 1, "decision": "reject"},
            {"index": 2, "decision": "accept"},
        ]
    )
    captured: dict = {}

    async def fake_resolve(session, fid, decisions, **kwargs):
        captured["feedback_id"] = fid
        captured["decisions"] = decisions
        captured.update(kwargs)
        return ApprovalOutcome(
            feedback=fb,
            already_processed=False,
            material_id=11,
            material_status="available",
            material_created=True,
        )

    monkeypatch.setattr(
        feedback_routes.feedback_approval_svc, "resolve", fake_resolve
    )
    resp = await feedback_routes.resolve_feedback(
        5,
        _req("accept", "reject", "accept"),
        session=AsyncMock(),
        principal=_principal(bound=7),
    )
    assert captured["scope_role_pack_id"] == 7
    assert captured["channel"] == "admin_web"
    assert captured["decisions"][0] == {
        "candidate_id": None, "decision": "accept", "reason": None,
        "note": None, "edits": None,
    }
    assert resp["accepted_candidate_count"] == 2
    assert resp["candidate_count"] == 3
    assert resp["material_id"] == 11


async def test_resolve_route_already_processed_is_409(monkeypatch):
    fb = _feedback()
    fb.assignee = "other"

    async def fake_resolve(*args, **kwargs):
        return ApprovalOutcome(feedback=fb, already_processed=True)

    monkeypatch.setattr(
        feedback_routes.feedback_approval_svc, "resolve", fake_resolve
    )
    with pytest.raises(VangoghError) as ei:
        await feedback_routes.resolve_feedback(
            5, _req("accept"), session=AsyncMock(), principal=_principal()
        )
    assert ei.value.code == "FEEDBACK_ALREADY_PROCESSED"
    assert ei.value.http_status == 409


async def test_revert_route_passes_scope_and_serializes(monkeypatch):
    fb = _feedback(status="new")
    captured: dict = {}

    async def fake_revert(session, fid, **kwargs):
        captured["feedback_id"] = fid
        captured.update(kwargs)
        return RevertOutcome(feedback=fb, archived_material_ids=[11])

    monkeypatch.setattr(feedback_routes.feedback_approval_svc, "revert", fake_revert)
    resp = await feedback_routes.revert_feedback(
        5,
        FeedbackActionReq(reason="选错了"),
        session=AsyncMock(),
        principal=_principal(bound=7),
    )
    assert captured["feedback_id"] == 5
    assert captured["actor"] == "ops"
    assert captured["reason"] == "选错了"
    assert captured["scope_role_pack_id"] == 7
    assert captured["channel"] == "admin_web"
    assert resp == {"ok": True, "status": "new", "archived_material_ids": [11]}


async def test_revert_route_propagates_409(monkeypatch):
    async def fake_revert(*args, **kwargs):
        raise VangoghError("FEEDBACK_NOT_HANDLED", "反馈处于待处理状态，无需退回", 409)

    monkeypatch.setattr(feedback_routes.feedback_approval_svc, "revert", fake_revert)
    with pytest.raises(VangoghError) as ei:
        await feedback_routes.revert_feedback(
            5, FeedbackActionReq(reason=None), session=AsyncMock(), principal=_principal()
        )
    assert ei.value.code == "FEEDBACK_NOT_HANDLED"
    assert ei.value.http_status == 409


def test_accepted_count_four_branches():
    accepted_count = feedback_approval_svc.accepted_count
    assert accepted_count(_feedback(status="new")) is None
    assert accepted_count(_feedback(status="accepted")) == 3
    assert accepted_count(_feedback(status="rejected")) == 0
    assert (
        accepted_count(
            _feedback(
                status="accepted",
                decisions=[
                    {"decision": "accept"},
                    {"decision": "reject"},
                    {"decision": "reject"},
                ],
            )
        )
        == 1
    )


def test_resolve_req_accepts_revision_and_forbids_unknown_edit_field():
    """审批修正请求体：只开放 summary / diff_or_new，结构化字段（asset_payload）422。"""
    from pydantic import ValidationError

    req = FeedbackResolveReq(
        decisions=[
            CandidateDecisionReq(
                decision="accept", note="补充", edits={"summary": "新概要"}
            )
        ]
    )
    dumped = req.decisions[0].model_dump()
    assert dumped["note"] == "补充"
    assert dumped["edits"] == {"summary": "新概要", "diff_or_new": None}
    with pytest.raises(ValidationError):
        CandidateDecisionReq(decision="accept", edits={"asset_payload": {"x": 1}})
