"""个人偏好后台只读路由。

偏好属个人数据，运营仅可观测、不可代写。列表 + 详情 + 历史 revisions。
"""
from __future__ import annotations

import difflib

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, require_perm
from vangogh.common.db import get_session
from vangogh.common.errors import VangoghError
from vangogh.common.models import (
    Token,
    UserPreference,
    UserPreferenceRevision,
)

router = APIRouter(prefix="/user-preferences", tags=["user-preferences"])

_UP_READ = Depends(require_perm("user_preferences.read"))


def _summary_dict(
    *,
    token_id: int,
    user_label: str | None,
    version: int,
    content_hash: str | None,
    content_bytes: int,
    source_client: str | None,
    sync_enabled: bool,
    updated_at,
) -> dict:
    return {
        "token_id": token_id,
        "user_label": user_label,
        "version": version,
        "content_hash": content_hash,
        "content_bytes": content_bytes,
        "source_client": source_client,
        "sync_enabled": sync_enabled,
        "updated_at": updated_at,
    }


@router.get("")
async def list_user_preferences(
    q: str | None = Query(None, description="按 user_label 模糊匹配"),
    sync_enabled: bool | None = None,
    limit: int = Query(100, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _UP_READ,
):
    content_bytes_col = func.coalesce(
        func.octet_length(UserPreference.content), 0
    ).label("content_bytes")
    stmt = (
        select(
            UserPreference.token_id,
            UserPreference.version,
            UserPreference.content_hash,
            content_bytes_col,
            UserPreference.source_client,
            UserPreference.sync_enabled,
            UserPreference.updated_at,
            Token.user_label,
        )
        .join(Token, Token.id == UserPreference.token_id, isouter=True)
        .order_by(UserPreference.updated_at.desc())
        .limit(limit)
    )
    if sync_enabled is not None:
        stmt = stmt.where(UserPreference.sync_enabled == sync_enabled)
    if q:
        stmt = stmt.where(Token.user_label.like(f"%{q}%"))
    rows = (await session.execute(stmt)).all()
    return [
        _summary_dict(
            token_id=r.token_id,
            user_label=r.user_label,
            version=r.version,
            content_hash=r.content_hash,
            content_bytes=r.content_bytes or 0,
            source_client=r.source_client,
            sync_enabled=r.sync_enabled,
            updated_at=r.updated_at,
        )
        for r in rows
    ]


@router.get("/{token_id}")
async def get_user_preference(
    token_id: int,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _UP_READ,
):
    result = (
        await session.execute(
            select(UserPreference, Token.user_label)
            .join(Token, Token.id == UserPreference.token_id, isouter=True)
            .where(UserPreference.token_id == token_id)
        )
    ).first()
    if result is None:
        raise VangoghError("USER_PREF_NOT_FOUND", f"token_id={token_id} 无偏好记录", 404)
    row, user_label = result
    content = row.content or ""
    return {
        **_summary_dict(
            token_id=row.token_id,
            user_label=user_label,
            version=row.version,
            content_hash=row.content_hash,
            content_bytes=len(content.encode("utf-8")),
            source_client=row.source_client,
            sync_enabled=row.sync_enabled,
            updated_at=row.updated_at,
        ),
        "content": row.content,
        "created_at": row.created_at,
    }


@router.get("/{token_id}/revisions")
async def list_user_preference_revisions(
    token_id: int,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _UP_READ,
):
    rows = (
        await session.execute(
            select(
                UserPreferenceRevision.id,
                UserPreferenceRevision.version,
                UserPreferenceRevision.content_hash,
                func.coalesce(
                    func.octet_length(UserPreferenceRevision.content_snapshot), 0
                ).label("content_bytes"),
                UserPreferenceRevision.source_client,
                UserPreferenceRevision.created_at,
            )
            .where(UserPreferenceRevision.token_id == token_id)
            .order_by(UserPreferenceRevision.version.desc())
        )
    ).all()
    return [
        {
            "id": r.id,
            "version": r.version,
            "content_hash": r.content_hash,
            "content_bytes": r.content_bytes or 0,
            "source_client": r.source_client,
            "created_at": r.created_at,
        }
        for r in rows
    ]


@router.get("/{token_id}/revisions/{revision_id}")
async def get_user_preference_revision(
    token_id: int,
    revision_id: int,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _UP_READ,
):
    row = (
        await session.execute(
            select(UserPreferenceRevision).where(
                UserPreferenceRevision.id == revision_id,
                UserPreferenceRevision.token_id == token_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise VangoghError("USER_PREF_REVISION_NOT_FOUND", "revision 不存在", 404)
    return {
        "id": row.id,
        "token_id": row.token_id,
        "version": row.version,
        "content_hash": row.content_hash,
        "content": row.content_snapshot,
        "source_client": row.source_client,
        "created_at": row.created_at,
    }


async def _revision_content(
    session: AsyncSession, token_id: int, version: int
) -> tuple[str, str]:
    """返回 (content, label) 给 diff 用。version=current 时取主表当前内容。"""
    if version == 0:
        return "", "(空)"
    main = (
        await session.execute(
            select(UserPreference).where(UserPreference.token_id == token_id)
        )
    ).scalar_one_or_none()
    if main is not None and main.version == version:
        return main.content or "", f"v{version} (当前)"
    rev = (
        await session.execute(
            select(UserPreferenceRevision).where(
                UserPreferenceRevision.token_id == token_id,
                UserPreferenceRevision.version == version,
            )
        )
    ).scalar_one_or_none()
    if rev is None:
        raise VangoghError(
            "USER_PREF_VERSION_NOT_FOUND",
            f"token_id={token_id} version={version} 不在历史中",
            404,
        )
    return rev.content_snapshot or "", f"v{version}"


@router.get("/{token_id}/diff")
async def diff_user_preference_versions(
    token_id: int,
    from_version: int = Query(..., alias="from"),
    to_version: int = Query(..., alias="to"),
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _UP_READ,
):
    """两版 unified diff。version=0 视为空内容（方便看「首次写入」差异）。"""
    if from_version == to_version:
        raise VangoghError("USER_PREF_DIFF_SAME", "from / to 不能相同", 400)
    a_text, a_label = await _revision_content(session, token_id, from_version)
    b_text, b_label = await _revision_content(session, token_id, to_version)
    diff_lines = list(
        difflib.unified_diff(
            a_text.splitlines(keepends=True),
            b_text.splitlines(keepends=True),
            fromfile=a_label,
            tofile=b_label,
            n=3,
        )
    )
    return {
        "from_version": from_version,
        "to_version": to_version,
        "from_label": a_label,
        "to_label": b_label,
        "unified_diff": "".join(diff_lines),
    }
