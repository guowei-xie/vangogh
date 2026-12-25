from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, in_scope, require_perm
from vangogh.admin.schemas import FeedbackActionReq, FeedbackResolveReq
from vangogh.admin.services import feedback_approval_svc
from vangogh.common.db import get_session
from vangogh.common.errors import VangoghError
from vangogh.common.models import Feedback, RolePack

router = APIRouter(prefix="/feedback", tags=["feedback"])

_FB_READ = Depends(require_perm("feedback.read"))
_FB_WRITE = Depends(require_perm("feedback.write"))


async def _require_feedback(
    session: AsyncSession, id: int, scope_role_pack_id: int | None
) -> Feedback:
    """载入反馈并校验数据域；范围外统一 404（比较规则见 auth.in_scope）。"""
    row = (
        await session.execute(select(Feedback).where(Feedback.id == id))
    ).scalar_one_or_none()
    if row is None or not in_scope(row.role_pack_id, scope_role_pack_id):
        raise VangoghError("FEEDBACK_NOT_FOUND", "反馈不存在", 404)
    return row


@router.get("")
async def list_feedback(
    status: str | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _FB_READ,
):
    stmt = select(Feedback).order_by(Feedback.created_at.desc())
    if status:
        stmt = stmt.where(Feedback.status == status)
    scope = principal.scoped_role_pack_id
    if scope is not None:
        stmt = stmt.where(Feedback.role_pack_id == scope)
    rows = (await session.execute(stmt)).scalars().all()
    rp_ids = {r.role_pack_id for r in rows if r.role_pack_id}
    rp_by_id: dict[int, tuple[str, str]] = {}
    if rp_ids:
        rp_rows = (
            await session.execute(
                select(RolePack.id, RolePack.code, RolePack.name).where(
                    RolePack.id.in_(rp_ids)
                )
            )
        ).all()
        rp_by_id = {rid: (code, name) for rid, code, name in rp_rows}
    return [
        {
            "id": r.id,
            "batch_id": r.batch_id,
            "user_label": r.user_label,
            "status": r.status,
            "role_pack_id": r.role_pack_id,
            "role_pack_code": rp_by_id.get(r.role_pack_id or 0, (None, None))[0],
            "role_pack_name": rp_by_id.get(r.role_pack_id or 0, (None, None))[1],
            "created_at": r.created_at,
            "candidate_count": len(r.candidates_json or []),
            "accepted_candidate_count": feedback_approval_svc.accepted_count(r),
            "has_context": bool(r.session_scenario and r.expected_outcome),
        }
        for r in rows
    ]


@router.get("/{id}")
async def get_feedback(
    id: int,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _FB_READ,
):
    row = await _require_feedback(session, id, principal.scoped_role_pack_id)
    rp = (
        await session.execute(
            select(RolePack.code, RolePack.name).where(RolePack.id == row.role_pack_id)
        )
    ).first() if row.role_pack_id else None
    return {
        "id": row.id,
        "batch_id": row.batch_id,
        "user_label": row.user_label,
        "status": row.status,
        "role_pack_id": row.role_pack_id,
        "role_pack_code": rp[0] if rp else None,
        "role_pack_name": rp[1] if rp else None,
        "created_at": row.created_at,
        "session_scenario": row.session_scenario,
        "expected_outcome": row.expected_outcome,
        "candidates": row.candidates_json,
        "candidate_decisions": row.candidate_decisions_json,
        # 已处理视图展示用：采纳候选替换为审批人修订版（与素材池同形），原稿仍在 candidates
        "display_candidates": feedback_approval_svc.display_candidates(row),
        "accepted_candidate_count": feedback_approval_svc.accepted_count(row),
    }


@router.post("/{id}/accept")
async def accept_feedback(
    id: int,
    req: FeedbackActionReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _FB_WRITE,
):
    outcome = await feedback_approval_svc.approve(
        session,
        id,
        action="accept",
        actor=principal.username,
        reason=req.reason,
        scope_role_pack_id=principal.scoped_role_pack_id,
        channel="admin_web",
    )
    feedback_approval_svc.raise_if_already_processed(outcome)
    return {
        "ok": True,
        "material_id": outcome.material_id,
        "material_status": outcome.material_status,
        "created": outcome.material_created,
    }


@router.post("/{id}/resolve")
async def resolve_feedback(
    id: int,
    req: FeedbackResolveReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _FB_WRITE,
):
    """逐条采纳/忽略；≥1 条采纳入素材池，全忽略等同整批忽略。"""
    outcome = await feedback_approval_svc.resolve(
        session,
        id,
        [d.model_dump() for d in req.decisions],
        actor=principal.username,
        reason=req.reason,
        scope_role_pack_id=principal.scoped_role_pack_id,
        channel="admin_web",
    )
    feedback_approval_svc.raise_if_already_processed(outcome)
    accepted, total = feedback_approval_svc.decision_counts(outcome.feedback)
    return {
        "ok": True,
        "status": outcome.feedback.status,
        "accepted_candidate_count": accepted,
        "candidate_count": total,
        "material_id": outcome.material_id,
        "material_status": outcome.material_status,
        "created": outcome.material_created,
    }


@router.post("/{id}/reject")
async def reject_feedback(
    id: int,
    req: FeedbackActionReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _FB_WRITE,
):
    outcome = await feedback_approval_svc.approve(
        session,
        id,
        action="reject",
        actor=principal.username,
        reason=req.reason,
        scope_role_pack_id=principal.scoped_role_pack_id,
        channel="admin_web",
    )
    feedback_approval_svc.raise_if_already_processed(outcome)
    return {"ok": True}


@router.post("/{id}/revert")
async def revert_feedback(
    id: int,
    req: FeedbackActionReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _FB_WRITE,
):
    """退回重审：已处理反馈回到待处理；关联的可用素材自动归档。

    待处理状态退回由服务层给 409（FEEDBACK_NOT_HANDLED）。
    """
    outcome = await feedback_approval_svc.revert(
        session,
        id,
        actor=principal.username,
        reason=req.reason,
        scope_role_pack_id=principal.scoped_role_pack_id,
        channel="admin_web",
    )
    return {
        "ok": True,
        "status": "new",
        "archived_material_ids": outcome.archived_material_ids,
    }
