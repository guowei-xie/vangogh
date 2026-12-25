"""后台个人访问令牌（PAT）业务逻辑。

PAT 是 kind='pat' 的 admin_token：与某个 AdminUser 绑定，Bearer 调 admin REST 时
解析回该账号的 RBAC 权限（见 admin/auth.py 的 Bearer 路径）。供运营技能等 headless
客户端替代原 Basic Auth 使用。明文仅在签发时返回一次，库内只存 sha256。

kind='session'（登录会话令牌）由登录通道（本地账号 / 飞书）经 issue_session_token 签发、
登出撤销；PAT 的查询/撤销一律限定 kind='pat'，避免运营在令牌列表里误操作他人的登录态。
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import invalidate_token_cache
from vangogh.common.auth import generate_token, hash_token
from vangogh.common.errors import VangoghError
from vangogh.common.models import AdminToken, AdminUser
from vangogh.common.timebase import now_utc as _now
from vangogh.common.timebase import utc_iso


async def _get_active_user(session: AsyncSession, admin_user_id: int) -> AdminUser:
    user = await session.get(AdminUser, admin_user_id)
    if user is None:
        raise VangoghError("ADMIN_USER_NOT_FOUND", "后台用户不存在", 404)
    if user.status != "active":
        raise VangoghError("ADMIN_USER_DISABLED", "该账号已停用，不能签发令牌", 409)
    return user


async def issue_session_token(
    session: AsyncSession,
    admin_user_id: int,
    *,
    ttl_days: int,
    label: str,
    created_by: str,
) -> tuple[str, datetime]:
    """签发 kind='session' 的登录会话令牌，返回 (明文, 过期时刻)。各登录通道共用。"""
    raw = generate_token()
    expires_at = _now() + timedelta(days=max(1, ttl_days))
    session.add(
        AdminToken(
            token_hash=hash_token(raw),
            admin_user_id=admin_user_id,
            kind="session",
            label=label,
            expires_at=expires_at,
            status="active",
            created_by=created_by,
        )
    )
    await session.commit()
    return raw, expires_at


async def revoke_user_sessions(session: AsyncSession, admin_user_id: int) -> int:
    """撤销某账号全部在用的会话令牌（改密 / 重置密码后强制重新登录），返回撤销条数。

    调用方负责 commit。PAT 不受影响（运营技能的 headless 凭据另行管理）。
    """
    rows = (
        await session.execute(
            select(AdminToken.id, AdminToken.token_hash).where(
                AdminToken.admin_user_id == admin_user_id,
                AdminToken.kind == "session",
                AdminToken.status == "active",
            )
        )
    ).all()
    if not rows:
        return 0
    await session.execute(
        update(AdminToken)
        .where(AdminToken.id.in_([r.id for r in rows]))
        .values(status="revoked", revoked_at=_now())
    )
    for r in rows:
        invalidate_token_cache(r.token_hash)
    return len(rows)


async def create_pat(
    session: AsyncSession,
    *,
    admin_user_id: int,
    label: str | None,
    expires_in_days: int | None,
    operator: str,
) -> dict:
    """签发一个 PAT，返回明文（仅此一次）。"""
    user = await _get_active_user(session, admin_user_id)
    raw = generate_token()
    expires_at = (
        _now() + timedelta(days=expires_in_days) if expires_in_days is not None else None
    )
    tok = AdminToken(
        token_hash=hash_token(raw),
        admin_user_id=user.id,
        kind="pat",
        label=label,
        expires_at=expires_at,
        status="active",
        created_by=operator,
    )
    session.add(tok)
    await session.commit()
    return {
        "token": raw,
        "id": tok.id,
        "admin_user_id": user.id,
        "username": user.username,
        "label": tok.label,
        "expires_at": tok.expires_at,
    }


async def list_pats(
    session: AsyncSession,
    *,
    admin_user_id: int | None = None,
    archived: bool | None = None,
) -> list[dict]:
    stmt = (
        select(AdminToken, AdminUser.username)
        .join(AdminUser, AdminUser.id == AdminToken.admin_user_id)
        .where(AdminToken.kind == "pat")
        .order_by(AdminToken.id.desc())
    )
    if admin_user_id is not None:
        stmt = stmt.where(AdminToken.admin_user_id == admin_user_id)
    # None / False = 只看在用；True = 只看已停用（revoked/expired）。
    if archived is True:
        stmt = stmt.where(AdminToken.status.in_(("revoked", "expired")))
    else:
        stmt = stmt.where(AdminToken.status == "active")
    rows = (await session.execute(stmt)).all()
    return [
        {
            "id": tok.id,
            "admin_user_id": tok.admin_user_id,
            "username": username,
            "label": tok.label,
            "status": tok.status,
            "expires_at": tok.expires_at,
            "last_used_at": tok.last_used_at,
            "created_at": tok.created_at,
            "created_by": tok.created_by,
        }
        for tok, username in rows
    ]


async def _get_pat(session: AsyncSession, pat_id: int, admin_user_id: int) -> AdminToken:
    tok = (
        await session.execute(
            select(AdminToken).where(AdminToken.id == pat_id, AdminToken.kind == "pat")
        )
    ).scalar_one_or_none()
    # 校验归属（PAT 是 admin-users 子资源），防止越权撤销/改期他人账号的令牌。
    if tok is None or tok.admin_user_id != admin_user_id:
        raise VangoghError("ADMIN_TOKEN_NOT_FOUND", "个人访问令牌不存在", 404)
    return tok


async def revoke_pat(session: AsyncSession, pat_id: int, admin_user_id: int) -> dict:
    tok = await _get_pat(session, pat_id, admin_user_id)
    tok.status = "revoked"
    tok.revoked_at = _now()
    await session.commit()
    # 立即清缓存，否则最长 60s 内旧 principal 仍可用。
    invalidate_token_cache(tok.token_hash)
    return {"id": tok.id}


async def update_pat_expires(
    session: AsyncSession,
    pat_id: int,
    expires_at: datetime | None,
    admin_user_id: int,
) -> dict:
    tok = await _get_pat(session, pat_id, admin_user_id)
    if tok.status != "active":
        raise VangoghError(
            "ADMIN_TOKEN_NOT_ACTIVE",
            f"令牌状态={tok.status}，仅 active 状态可修改有效期",
            400,
        )
    if expires_at is not None:
        if expires_at.tzinfo is not None:
            expires_at = expires_at.astimezone(UTC).replace(tzinfo=None)
        if expires_at <= _now():
            raise VangoghError(
                "EXPIRES_IN_PAST",
                "新有效期必须晚于当前时间；如需立即失效请使用『撤销』",
                400,
            )
    tok.expires_at = expires_at
    await session.commit()
    invalidate_token_cache(tok.token_hash)
    return {"id": tok.id, "expires_at": utc_iso(tok.expires_at)}
