"""提案池：列表 / 详情 / 添加修订 / 选中 / 应用 / 拒绝。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, require_perm
from vangogh.admin.schemas import (
    AddRevisionReq,
    ApplyProposalReq,
    CreateProposalReq,
    SelectRevisionReq,
)
from vangogh.admin.services import change_proposal_svc
from vangogh.common.contract_refs import payload_warnings
from vangogh.common.db import get_session
from vangogh.common.models import ChangeProposal

router = APIRouter(prefix="/change-proposals", tags=["change-proposals"])

_CP_READ = Depends(require_perm("change_proposals.read"))
_CP_WRITE = Depends(require_perm("change_proposals.write"))


@router.get("")
async def list_change_proposals(
    status: str | None = Query(default=None),
    target_kind: str | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _CP_READ,
):
    return await change_proposal_svc.list_proposals(
        session,
        status,
        target_kind,
        scope_role_pack_id=principal.scoped_role_pack_id,
        viewer=principal.username,
    )


@router.post("")
async def create_change_proposal(
    req: CreateProposalReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _CP_WRITE,
):
    """admin 侧直建 proposal；不经 feedback 链路。返回 draft 状态，仍需 add_revision 才能 apply。"""
    proposal = await change_proposal_svc.create_proposal(
        session,
        target_kind=req.target_kind,
        target_code=req.target_code,
        kind=req.kind,
        summary=req.summary,
        base_payload=req.base_payload,
        created_by=principal.username,
        scope_role_pack_id=principal.scoped_role_pack_id,
    )
    return {"id": proposal.id, "status": proposal.status}


@router.get("/{id}")
async def get_change_proposal(
    id: int,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _CP_READ,
):
    return await change_proposal_svc.get_proposal(
        session,
        id,
        scope_role_pack_id=principal.scoped_role_pack_id,
        viewer=principal.username,
    )


@router.post("/{id}/revisions")
async def add_revision(
    id: int,
    req: AddRevisionReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _CP_WRITE,
):
    revision = await change_proposal_svc.add_revision(
        session,
        proposal_id=id,
        source=req.source,
        author=principal.username,
        payload=req.payload,
        rationale=req.rationale,
        model_name=req.model_name,
        scope_role_pack_id=principal.scoped_role_pack_id,
    )
    proposal = await session.get(ChangeProposal, id)
    warnings = await payload_warnings(
        session, proposal.target_kind, req.payload
    )
    return {"revision_id": revision.id, "proposal_status": "proposed", "warnings": warnings}


@router.post("/{id}/select")
async def select_revision(
    id: int,
    req: SelectRevisionReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _CP_WRITE,
):
    await change_proposal_svc.select_revision(
        session, id, req.revision_id,
        scope_role_pack_id=principal.scoped_role_pack_id,
    )
    return {"ok": True}


@router.post("/{id}/apply")
async def apply_proposal(
    id: int,
    req: ApplyProposalReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _CP_WRITE,
):
    result = await change_proposal_svc.apply_proposal(
        session, id, req.revision_id, principal.username,
        scope_role_pack_id=principal.scoped_role_pack_id,
    )
    return {"ok": True, **result}


@router.post("/{id}/reject")
async def reject_proposal(
    id: int,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _CP_WRITE,
):
    await change_proposal_svc.reject_proposal(
        session, id, principal.username,
        scope_role_pack_id=principal.scoped_role_pack_id,
    )
    return {"ok": True}
