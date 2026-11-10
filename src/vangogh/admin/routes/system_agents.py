"""全局 Agent（如 data-collector）后台管理路由（Chunk 13）。

每个 name 同时只允许 1 条 active；draft 可改、可发布；发布时旧 active 自动 archived。
历史 archived 永久保留，便于审计与回滚。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, require_perm
from vangogh.admin.schemas import (
    SystemAgentCreateReq,
    SystemAgentPatchReq,
    SystemAgentReleaseReq,
)
from vangogh.admin.services import user_display
from vangogh.common.db import get_session
from vangogh.common.errors import VangoghError
from vangogh.common.hashing import sha256_tagged
from vangogh.common.models import SystemAgent

router = APIRouter(prefix="/system-agents", tags=["system-agents"])

_SA_READ = Depends(require_perm("system_agents.read"))
_SA_WRITE = Depends(require_perm("system_agents.write"))


def _checksum(content: str) -> str:
    return sha256_tagged(content)


async def _get_or_404(session: AsyncSession, id: int) -> SystemAgent:
    row = (
        await session.execute(select(SystemAgent).where(SystemAgent.id == id))
    ).scalar_one_or_none()
    if row is None:
        raise VangoghError("SYSTEM_AGENT_NOT_FOUND", "全局 agent 不存在", 404)
    return row


def _serialize(row: SystemAgent, names: dict[str, str]) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "version": row.version,
        "status": row.status,
        "checksum": row.checksum,
        "change_summary": row.change_summary,
        "updated_by": row.updated_by,
        "updated_by_display": user_display.label(row.updated_by, names),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


@router.get("")
async def list_system_agents(
    name: str | None = None,
    archived: bool | None = Query(
        None,
        description=(
            "None=只看在用（draft/active，默认）；True=只看 archived；False 等价默认。"
        ),
    ),
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _SA_READ,
):
    stmt = select(SystemAgent).order_by(SystemAgent.name, SystemAgent.id.desc())
    if name:
        stmt = stmt.where(SystemAgent.name == name)
    if archived is True:
        stmt = stmt.where(SystemAgent.status == "archived")
    else:
        stmt = stmt.where(SystemAgent.status != "archived")
    rows = (await session.execute(stmt)).scalars().all()
    names = await user_display.resolve_display_names(
        session, [r.updated_by for r in rows]
    )
    return [_serialize(r, names) for r in rows]


@router.get("/{id}")
async def get_system_agent(
    id: int,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _SA_READ,
):
    row = await _get_or_404(session, id)
    names = await user_display.resolve_display_names(session, [row.updated_by])
    return {**_serialize(row, names), "content_md": row.content_md}


@router.post("")
async def create_draft(
    req: SystemAgentCreateReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _SA_WRITE,
):
    dup = (
        await session.execute(
            select(SystemAgent).where(
                SystemAgent.name == req.name, SystemAgent.version == req.version
            )
        )
    ).scalar_one_or_none()
    if dup:
        raise VangoghError(
            "SYSTEM_AGENT_EXISTS",
            f"{req.name}:{req.version} 已存在",
            409,
        )
    row = SystemAgent(
        name=req.name,
        version=req.version,
        content_md=req.content_md,
        checksum=_checksum(req.content_md),
        status="draft",
        change_summary=req.change_summary,
        updated_by=principal.username,
    )
    session.add(row)
    await session.commit()
    return {"id": row.id}


@router.patch("/{id}")
async def patch_draft(
    id: int,
    req: SystemAgentPatchReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _SA_WRITE,
):
    row = await _get_or_404(session, id)
    if row.status != "draft":
        raise VangoghError(
            "STATUS_NOT_EDITABLE",
            f"全局 agent 当前状态={row.status}，仅 draft 可改",
            409,
        )
    data = req.model_dump(exclude_unset=True)
    if "content_md" in data:
        row.content_md = data["content_md"]
        row.checksum = _checksum(row.content_md)
    if "change_summary" in data:
        row.change_summary = data["change_summary"]
    row.updated_by = principal.username
    await session.commit()
    return {"ok": True}


@router.post("/{id}/release")
async def release_draft(
    id: int,
    req: SystemAgentReleaseReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _SA_WRITE,
):
    """draft → active；同 name 下当前 active 自动 archived。"""
    row = await _get_or_404(session, id)
    if row.status != "draft":
        raise VangoghError(
            "STATUS_NOT_RELEASABLE",
            f"全局 agent 当前状态={row.status}，仅 draft 可发布",
            409,
        )
    current_active = (
        await session.execute(
            select(SystemAgent).where(
                SystemAgent.name == row.name,
                SystemAgent.status == "active",
                SystemAgent.id != row.id,
            )
        )
    ).scalar_one_or_none()
    if current_active is not None:
        current_active.status = "archived"
    row.status = "active"
    row.updated_by = principal.username
    await session.commit()
    return {"ok": True, "archived_id": current_active.id if current_active else None}


@router.post("/{id}/archive")
async def archive_agent(
    id: int,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _SA_WRITE,
):
    """归档 active 或 draft；归档 active 后该 name 暂无 active 版本，插件将拉不到——慎用。"""
    row = await _get_or_404(session, id)
    if row.status == "archived":
        return {"ok": True}
    row.status = "archived"
    row.updated_by = principal.username
    await session.commit()
    return {"ok": True}


@router.post("/{id}/restore")
async def restore_agent(
    id: int,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _SA_WRITE,
):
    """归档恢复：archived → draft。不自动恢复为 active，运营仍需重新走 release。"""
    row = await _get_or_404(session, id)
    if row.status != "archived":
        raise VangoghError(
            "SYSTEM_AGENT_NOT_ARCHIVED",
            f"全局 agent 当前状态={row.status}，无需恢复",
            409,
        )
    row.status = "draft"
    row.updated_by = principal.username
    await session.commit()
    return {"ok": True}
