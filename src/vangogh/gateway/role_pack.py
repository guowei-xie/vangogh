"""服务端拼装 role_pack JSON。

返回策略（ 重定义）：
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

    candidates = version_candidates(pinned, role.current_version)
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


def version_candidates(pinned: str | None, current: str | None) -> list[str]:
    """一个 token 在某角色下的版本解析顺序：固定版本优先，其次发布中版本。

    get_role_pack（下载）与 list_role_packs（问版本）共用这一份规则——两边口径不一致时，
    固定了版本的用户每个会话都会被判成「有更新」，重新下载并被提示重启。
    """
    out: list[str] = []
    if pinned:
        out.append(pinned)
    if current and current not in out:
        out.append(current)
    return out


async def list_user_role_packs(
    session: AsyncSession, role_pack_ids: frozenset[int], token_id: int | None = None
) -> list[dict[str, str]]:
    """列出 token 可用的角色；current_version 是该 token **实际会拿到的**版本。

    与 fetch_manifest_for 同一解析规则：固定版本（且版本行存在）优先，否则发布中版本。
    一个可用版本都没有的角色（从未发布、或版本行缺失）不列出：列出来客户端也下载不到，
    只会让整批角色同步失败。
    """
    if not role_pack_ids:
        return []
    rows = (
        await session.execute(
            select(RolePack)
            .where(RolePack.id.in_(role_pack_ids))
            .where(RolePack.status == "active")
        )
    ).scalars().all()
    if not rows:
        return []
    ids = [r.id for r in rows]
    pins: dict[int, str] = {}
    if token_id is not None:
        pins = {
            rp_id: ver
            for rp_id, ver in (
                await session.execute(
                    select(TokenRolePack.role_pack_id, TokenRolePack.pinned_version)
                    .where(TokenRolePack.token_id == token_id)
                    .where(TokenRolePack.role_pack_id.in_(ids))
                )
            ).all()
            if ver
        }
    cands = {r.id: version_candidates(pins.get(r.id), r.current_version) for r in rows}
    wanted = {v for vs in cands.values() for v in vs}
    existing: set[tuple[int, str]] = set()
    if wanted:
        existing = {
            (rp_id, ver)
            for rp_id, ver in (
                await session.execute(
                    select(RolePackVersion.role_pack_id, RolePackVersion.version)
                    .where(RolePackVersion.role_pack_id.in_(ids))
                    .where(RolePackVersion.version.in_(wanted))
                )
            ).all()
        }
    out: list[dict[str, str]] = []
    for r in rows:
        effective = next(
            (v for v in cands[r.id] if (r.id, v) in existing),
            None,
        )
        if effective is None:
            continue
        out.append({
            "code": r.code,
            "name": r.name,
            "description": r.description or "",
            "current_version": effective,
        })
    return out
