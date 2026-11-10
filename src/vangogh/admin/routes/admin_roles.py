"""后台角色管理路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, require_perm
from vangogh.admin.schemas import (
    AdminRoleCreateReq,
    AdminRoleDetailResp,
    AdminRoleListItem,
    AdminRolePatchReq,
)
from vangogh.admin.services import admin_role_svc
from vangogh.common.db import get_session

router = APIRouter(prefix="/admin-roles", tags=["admin-roles"])


@router.get("", response_model=list[AdminRoleListItem])
async def list_admin_roles(
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = Depends(require_perm("admin_roles.read")),
):
    return await admin_role_svc.list_roles(session)


@router.post("", response_model=AdminRoleDetailResp)
async def create_admin_role(
    req: AdminRoleCreateReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = Depends(require_perm("admin_roles.write")),
):
    return await admin_role_svc.create_role(
        session,
        code=req.code,
        name=req.name,
        description=req.description,
        permission_codes=req.permission_codes,
        operator=principal.username,
    )


@router.get("/{role_id}", response_model=AdminRoleDetailResp)
async def get_admin_role(
    role_id: int,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = Depends(require_perm("admin_roles.read")),
):
    return await admin_role_svc.get_role(session, role_id)


@router.patch("/{role_id}", response_model=AdminRoleDetailResp)
async def patch_admin_role(
    role_id: int,
    req: AdminRolePatchReq,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = Depends(require_perm("admin_roles.write")),
):
    return await admin_role_svc.patch_role(
        session,
        role_id=role_id,
        name=req.name,
        description=req.description,
        permission_codes=req.permission_codes,
    )


@router.delete("/{role_id}")
async def delete_admin_role(
    role_id: int,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = Depends(require_perm("admin_roles.write")),
):
    await admin_role_svc.delete_role(session, role_id)
    return {"ok": True}
