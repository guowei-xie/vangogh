from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, require_perm
from vangogh.admin.schemas import TableMetaUpdateReq
from vangogh.admin.services import data_app_svc, impact_svc, scope_svc
from vangogh.common.config import get_config
from vangogh.common.db import get_session
from vangogh.common.errors import TableNotFound, VangoghError
from vangogh.common.models import TablesMeta
from vangogh.common.timebase import utc_iso

router = APIRouter(prefix="/tables", tags=["tables"])

_TABLES_READ = Depends(require_perm("tables.read"))
_TABLES_WRITE = Depends(require_perm("tables.write"))


@router.get("")
async def list_tables(
    archived: bool | None = Query(
        None,
        description="None/False=只看在用（enabled=True，默认）；True=只看已下线（归档页用）。",
    ),
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _TABLES_READ,
):
    rows = (
        await session.execute(
            select(TablesMeta).where(TablesMeta.enabled.is_(archived is not True))
        )
    ).scalars().all()
    # 已下线的表下线前已确认无生效引用、之后也进不了新版本，归档页不必再算引用
    impact = {} if archived is True else await impact_svc.list_asset_impact(session, "table_doc")
    sources = get_config().data_sources
    return [
        {
            "name": r.name,
            "schema": r.schema_name,
            "sensitivity": r.sensitivity,
            "description": r.description,
            "last_synced_at": utc_iso(r.last_synced_at),
            "source_code": r.source_code,
            "enabled": r.enabled,
            # 仅「config 有该段且已停用」为 False；本地表 / config 缺段（错误需暴露）均为 True
            "source_enabled": getattr(sources.get(r.source_code or ""), "enabled", True),
            "column_count": len(r.columns_json or []),
            "active_refs": impact.get(r.name, []),
        }
        for r in rows
    ]


@router.get("/{name}")
async def get_table(
    name: str,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _TABLES_READ,
):
    row = await _get_or_404(session, name)
    refs = await impact_svc.list_referencing_versions(session, "table_doc", name)
    return {
        "name": row.name,
        "schema": row.schema_name,
        "sensitivity": row.sensitivity,
        "description": row.description,
        "columns": row.columns_json,
        "last_synced_at": utc_iso(row.last_synced_at),
        "source_code": row.source_code,
        "enabled": row.enabled,
        "references": refs,
    }


async def _get_or_404(session: AsyncSession, name: str) -> TablesMeta:
    row = (
        await session.execute(select(TablesMeta).where(TablesMeta.name == name))
    ).scalar_one_or_none()
    if row is None:
        raise TableNotFound(name, where="")
    return row


async def _get_landable(session: AsyncSession, name: str, principal: AdminPrincipal) -> TablesMeta:
    """写接口共用：取行 + 落地门槛（被其他角色包 table_acl 引用的表只能由全量视角运营改）。"""
    row = await _get_or_404(session, name)
    await scope_svc.ensure_can_land(
        session,
        target_kind="table_doc",
        target_code=name,
        scope_role_pack_id=principal.scoped_role_pack_id,
    )
    return row


async def _set_enabled(
    session: AsyncSession, name: str, principal: AdminPrincipal, enabled: bool
) -> dict[str, bool]:
    row = await _get_landable(session, name, principal)
    if not enabled:
        # 网关随即拒查这张表：仍被生效角色包 / 数据应用引用时拒绝，先解除引用
        role_refs = await impact_svc.list_referencing_versions(session, "table_doc", name)
        app_refs = await data_app_svc.list_live_apps_using_table(session, name)
        if role_refs or app_refs:
            raise VangoghError(
                "TABLE_IN_USE",
                f"表 {name} 仍被 {len(role_refs)} 个角色包生效版本、{len(app_refs)} 个数据应用引用，"
                "请先移除引用再下线",
                409,
                details={"role_packs": role_refs, "data_apps": app_refs},
            )
    row.enabled = enabled
    await session.commit()
    return {"ok": True}


@router.post("/{name}/disable")
async def disable_table(
    name: str,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _TABLES_WRITE,
):
    return await _set_enabled(session, name, principal, False)


@router.post("/{name}/enable")
async def enable_table(
    name: str,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _TABLES_WRITE,
):
    return await _set_enabled(session, name, principal, True)


@router.patch("/{name}")
async def patch_table(
    name: str,
    req: TableMetaUpdateReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _TABLES_WRITE,
):
    row = await _get_landable(session, name, principal)
    if req.description is not None:
        row.description = req.description
    if req.sensitivity is not None:
        if req.sensitivity not in {"public", "internal", "sensitive"}:
            raise VangoghError("BAD_SENSITIVITY", "非法 sensitivity", 400)
        row.sensitivity = req.sensitivity
    if req.columns_json is not None:
        row.columns_json = req.columns_json
    await session.commit()
    return {"ok": True}


