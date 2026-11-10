"""数据应用（对外 SQL 取数服务）管理路由。"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, require_perm
from vangogh.admin.schemas import (
    CreateDataAppKeyReq,
    CreateDataAppKeyResp,
    CreateDataAppReq,
    DataAppDryRunReq,
    DataAppPatchReq,
    ReplaceDataAppAclReq,
    ReplaceDataAppTemplatesReq,
)
from vangogh.admin.services import data_app_svc
from vangogh.common.db import get_session

router = APIRouter(prefix="/data-apps", tags=["data-apps"])

_READ = Depends(require_perm("data_apps.read"))
_WRITE = Depends(require_perm("data_apps.write"))


@router.get("")
async def list_apps(
    status: str | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _READ,
):
    return await data_app_svc.list_apps(session, status)


@router.post("")
async def create_app(
    req: CreateDataAppReq,
    session: AsyncSession = Depends(get_session),
    p: AdminPrincipal = _WRITE,
):
    result = await data_app_svc.create_app(session, req, created_by=p.username)
    return {"ok": True, **result}


@router.get("/{app_id}")
async def get_app_detail(
    app_id: int,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _READ,
):
    return await data_app_svc.get_app_detail(session, app_id)


@router.patch("/{app_id}")
async def update_app(
    app_id: int,
    req: DataAppPatchReq,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _WRITE,
):
    result = await data_app_svc.update_app(session, app_id, req)
    return {"ok": True, **result}


@router.put("/{app_id}/acl")
async def replace_acl(
    app_id: int,
    req: ReplaceDataAppAclReq,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _WRITE,
):
    stats = await data_app_svc.replace_acl(session, app_id, req.entries)
    return {"ok": True, **stats}


@router.put("/{app_id}/templates")
async def replace_templates(
    app_id: int,
    req: ReplaceDataAppTemplatesReq,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _WRITE,
):
    stats = await data_app_svc.replace_templates(session, app_id, req.template_codes)
    return {"ok": True, **stats}


@router.post("/{app_id}/keys", response_model=CreateDataAppKeyResp)
async def issue_key(
    app_id: int,
    req: CreateDataAppKeyReq,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _WRITE,
):
    """签发 API key；明文仅本次响应返回一次。"""
    return await data_app_svc.issue_key(session, app_id, req)


@router.post("/{app_id}/keys/{key_id}/revoke")
async def revoke_key(
    app_id: int,
    key_id: int,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _WRITE,
):
    result = await data_app_svc.revoke_key(session, app_id, key_id)
    return {"ok": True, **result}


@router.get("/{app_id}/audit")
async def query_audit(
    app_id: int,
    from_ts: datetime | None = Query(default=None, alias="from"),
    to_ts: datetime | None = Query(default=None, alias="to"),
    ok: bool | None = Query(default=None),
    limit: int = Query(default=200, le=1000),
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _READ,
):
    return await data_app_svc.query_audit(
        session, app_id, from_ts=from_ts, to_ts=to_ts, ok=ok, limit=limit
    )


@router.post("/{app_id}/dry-run")
async def dry_run(
    app_id: int,
    req: DataAppDryRunReq,
    session: AsyncSession = Depends(get_session),
    p: AdminPrincipal = _WRITE,
):
    """以该应用身份试跑模板/SQL；走线上同款校验与脱敏，不占应用限流额度。"""
    return await data_app_svc.dry_run(session, app_id, req, actor=p.username)
