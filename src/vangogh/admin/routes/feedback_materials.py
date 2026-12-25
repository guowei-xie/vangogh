"""反馈素材池：审核通过后的反馈素材列表、详情与归档。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, require_perm
from vangogh.admin.schemas import FeedbackActionReq, FeedbackMaterialProposeReq
from vangogh.admin.services import feedback_material_svc
from vangogh.common.db import get_session

router = APIRouter(prefix="/feedback-materials", tags=["feedback-materials"])
SESSION_DEP = Depends(get_session)

_FM_READ = Depends(require_perm("feedback_materials.read"))
_FM_WRITE = Depends(require_perm("feedback_materials.write"))


@router.get("")
async def list_feedback_materials(
    status: str | None = Query(default=None),
    target_kind: str | None = Query(default=None),
    limit: int | None = Query(default=None, ge=1, le=200),
    reviewer_revised: bool | None = Query(default=None),
    session: AsyncSession = SESSION_DEP,
    principal: AdminPrincipal = _FM_READ,
):
    return await feedback_material_svc.list_materials(
        session,
        status=status,
        target_kind=target_kind,
        limit=limit,
        reviewer_revised=reviewer_revised,
        scope_role_pack_id=principal.scoped_role_pack_id,
    )


@router.get("/{id}")
async def get_feedback_material(
    id: int,
    session: AsyncSession = SESSION_DEP,
    principal: AdminPrincipal = _FM_READ,
):
    return await feedback_material_svc.get_material(
        session, id, scope_role_pack_id=principal.scoped_role_pack_id
    )


@router.post("/{id}/propose")
async def propose_feedback_material(
    id: int,
    req: FeedbackMaterialProposeReq,
    session: AsyncSession = SESSION_DEP,
    principal: AdminPrincipal = _FM_WRITE,
):
    return await feedback_material_svc.propose_from_material(
        session,
        material_id=id,
        target_kind=req.target_kind,
        target_code=req.target_code,
        kind=req.kind,
        payload=req.payload,
        agent_label=principal.username,
        created_by=principal.username,
        model_name=req.model_name,
        rationale=req.rationale,
        scope_role_pack_id=principal.scoped_role_pack_id,
    )


@router.post("/{id}/archive")
async def archive_feedback_material(
    id: int,
    req: FeedbackActionReq,
    session: AsyncSession = SESSION_DEP,
    principal: AdminPrincipal = _FM_WRITE,
):
    row = await feedback_material_svc.archive_material(
        session,
        material_id=id,
        actor=principal.username,
        reason=req.reason,
        scope_role_pack_id=principal.scoped_role_pack_id,
    )
    return {"ok": True, "material_id": row.id, "status": row.status}


@router.post("/{id}/restore")
async def restore_feedback_material(
    id: int,
    session: AsyncSession = SESSION_DEP,
    principal: AdminPrincipal = _FM_WRITE,
):
    row = await feedback_material_svc.restore_material(
        session, id, scope_role_pack_id=principal.scoped_role_pack_id
    )
    return {"ok": True, "material_id": row.id, "status": row.status}
