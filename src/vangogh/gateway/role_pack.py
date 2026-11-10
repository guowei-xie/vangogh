"""服务端拼装 role_pack JSON。

返回策略（PRD §3 重定义）：
1. 如果该 token 在该 role_pack 下有 pinned_version，则返回 pinned 版本 manifest；
2. 否则返回 role.current_version 对应的 manifest（即"发布中"版本）。

后续可在此处实时拼装 references 三件套（基于 role_assets + metric_defs 等）。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.auth import TokenCtx
from vangogh.common.errors import VangoghError
from vangogh.common.models import RolePack, RolePackVersion, TokenRolePack


async def fetch_manifest_for(
    session: AsyncSession, ctx: TokenCtx, role: RolePack
) -> tuple[dict[str, Any], str, str]:
    """返回 (manifest_json, version, checksum)。

    解析顺序：(token_id, role_pack_id).pinned_version → role.current_version。
    pinned_version 指向不存在的版本时回退到 current_version，保证客户端不会被
    一条孤立的 pin 卡死；如果 current_version 也缺失再报 ROLE_NO_VERSION。

    role / version / change_summary / checksum 由 compose_version 保证写入，
    本函数直接透传 DB 现有值，不再做兜底回填。
    """
    pinned = (
        await session.execute(
            select(TokenRolePack.pinned_version)
            .where(TokenRolePack.token_id == ctx.token_id)
            .where(TokenRolePack.role_pack_id == role.id)
        )
    ).scalar_one_or_none()

    candidates: list[str] = []
    if pinned:
        candidates.append(pinned)
    if role.current_version and role.current_version not in candidates:
        candidates.append(role.current_version)
    if not candidates:
        raise VangoghError("ROLE_NO_VERSION", f"角色 {role.code} 无发布版本", 404)

    row: RolePackVersion | None = None
    for ver in candidates:
        row = (
            await session.execute(
                select(RolePackVersion).where(
                    RolePackVersion.role_pack_id == role.id,
                    RolePackVersion.version == ver,
                )
            )
        ).scalar_one_or_none()
        if row is not None:
            break
    if row is None:
        raise VangoghError("ROLE_NO_VERSION", f"角色 {role.code} 无可用版本", 404)

    manifest = dict(row.manifest_json or {})
    manifest["version"] = row.version
    manifest["change_summary"] = row.change_summary or ""
    manifest["checksum"] = row.checksum
    return manifest, row.version, row.checksum


async def list_user_role_packs(
    session: AsyncSession, role_pack_ids: frozenset[int]
) -> list[dict[str, str]]:
    if not role_pack_ids:
        return []
    rows = (
        await session.execute(
            select(RolePack)
            .where(RolePack.id.in_(role_pack_ids))
            .where(RolePack.status == "active")
        )
    ).scalars().all()
    return [
        {
            "code": r.code,
            "name": r.name,
            "description": r.description or "",
            "current_version": r.current_version or "",
        }
        for r in rows
    ]
