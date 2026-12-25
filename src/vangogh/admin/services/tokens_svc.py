"""Token 业务逻辑。 & §10.1。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.schemas import CreateTokenReq, CreateTokenResp
from vangogh.common.auth import generate_token, hash_token
from vangogh.common.errors import VangoghError
from vangogh.common.models import RolePack, Token, TokenRolePack
from vangogh.common.timebase import utc_iso


async def _resolve_role_pack_ids(
    session: AsyncSession, codes: list[str]
) -> list[RolePack]:
    if not codes:
        return []
    rows = (
        await session.execute(select(RolePack).where(RolePack.code.in_(codes)))
    ).scalars().all()
    found = {r.code for r in rows}
    missing = set(codes) - found
    if missing:
        raise VangoghError("ROLE_PACK_NOT_FOUND", f"未找到角色包: {sorted(missing)}", 404)
    return list(rows)


async def create_or_bind_token(
    session: AsyncSession, req: CreateTokenReq
) -> CreateTokenResp:
    """已有 token：追加绑定；无 token：新建并展示一次。"""
    packs = await _resolve_role_pack_ids(session, req.role_pack_codes)
    pack_ids = [p.id for p in packs]

    existing = (
        await session.execute(
            select(Token).where(Token.user_label == req.user_label)
        )
    ).scalar_one_or_none()

    if existing is not None:
        if existing.status != "active":
            raise VangoghError(
                "TOKEN_NOT_ACTIVE",
                f"用户 {req.user_label} 的 token 状态={existing.status}，"
                f"不能新建也不能追加绑定——user_label 全局唯一，"
                f"该记录已存在且非 active。若原意是换一串明文，"
                f"请对 active 的 token 用「重置 Token」；"
                f"已吊销的记录无法恢复，需换用新的 user_label",
                400,
            )
        # 追加角色绑定（已存在的跳过）
        already = (
            await session.execute(
                select(TokenRolePack.role_pack_id).where(
                    TokenRolePack.token_id == existing.id
                )
            )
        ).scalars().all()
        already_set = set(already)
        for pid in pack_ids:
            if pid in already_set:
                continue
            session.add(
                TokenRolePack(
                    token_id=existing.id,
                    role_pack_id=pid,
                    granted_by=None,
                    oa_ref=req.oa_ref,
                )
            )
        await session.commit()
        return CreateTokenResp(
            token=None,
            token_id=existing.id,
            user_label=existing.user_label,
            expires_at=existing.expires_at,
            role_pack_codes=req.role_pack_codes,
            new_token=False,
        )

    # 新建
    raw = generate_token()
    th = hash_token(raw)
    expires_at = (
        datetime.now(UTC).replace(tzinfo=None) + timedelta(days=req.expires_in_days)
        if req.expires_in_days is not None
        else None
    )
    tk = Token(
        token_hash=th,
        user_label=req.user_label,
        expires_at=expires_at,
        status="active",
        oa_ref=req.oa_ref,
    )
    session.add(tk)
    await session.flush()
    for pid in pack_ids:
        session.add(
            TokenRolePack(
                token_id=tk.id,
                role_pack_id=pid,
                granted_by=None,
                oa_ref=req.oa_ref,
            )
        )
    await session.commit()
    return CreateTokenResp(
        token=raw,
        token_id=tk.id,
        user_label=tk.user_label,
        expires_at=tk.expires_at,
        role_pack_codes=req.role_pack_codes,
        new_token=True,
    )


async def regenerate_token(session: AsyncSession, token_id: int) -> dict:
    """废弃旧 token_hash，生成新的原始 token 并返回（仅返回一次）。"""
    tk = (
        await session.execute(select(Token).where(Token.id == token_id))
    ).scalar_one_or_none()
    if tk is None:
        raise VangoghError("TOKEN_NOT_FOUND", "token 不存在", 404)
    if tk.status != "active":
        raise VangoghError(
            "TOKEN_NOT_ACTIVE",
            f"token 状态={tk.status}，仅 active 状态可重置——已吊销的 token 不可恢复",
            400,
        )
    raw = generate_token()
    tk.token_hash = hash_token(raw)
    await session.commit()
    return {"token": raw, "token_id": tk.id, "user_label": tk.user_label}


async def revoke_token(session: AsyncSession, token_id: int) -> dict[str, str]:
    """吊销 token；返回 user_label 供前端 toast 提示「已吊销 {user_label}」。"""
    tk = (
        await session.execute(select(Token).where(Token.id == token_id))
    ).scalar_one_or_none()
    if tk is None:
        raise VangoghError("TOKEN_NOT_FOUND", "token 不存在", 404)
    tk.status = "revoked"
    tk.revoked_at = datetime.now(UTC).replace(tzinfo=None)
    await session.commit()
    return {"user_label": tk.user_label}


async def update_token_expires(
    session: AsyncSession,
    token_id: int,
    expires_at: datetime | None,
) -> dict:
    """更新 token 的过期时间。None = 永久；非空时拒收已过期的时间点。"""
    tk = (
        await session.execute(select(Token).where(Token.id == token_id))
    ).scalar_one_or_none()
    if tk is None:
        raise VangoghError("TOKEN_NOT_FOUND", "token 不存在", 404)
    if tk.status != "active":
        raise VangoghError(
            "TOKEN_NOT_ACTIVE",
            f"token 状态={tk.status}，仅 active 状态可修改有效期——已吊销的 token 不可恢复",
            400,
        )
    if expires_at is not None:
        # 兼容前端可能传 tz-aware 时间，统一存 naive UTC
        if expires_at.tzinfo is not None:
            expires_at = expires_at.astimezone(UTC).replace(tzinfo=None)
        if expires_at <= datetime.now(UTC).replace(tzinfo=None):
            raise VangoghError(
                "EXPIRES_IN_PAST",
                "新有效期必须晚于当前时间；如需立即失效请使用『吊销』",
                400,
            )
    tk.expires_at = expires_at
    await session.commit()
    return {
        "token_id": tk.id,
        "user_label": tk.user_label,
        "expires_at": utc_iso(tk.expires_at),
    }


async def replace_token_roles(
    session: AsyncSession, token_id: int, codes: list[str], oa_ref: str | None
) -> dict[str, int]:
    """全量替换 token 的角色包绑定（PUT 语义，单事务执行 diff）。

    返回 {added, removed, unchanged} 统计，便于审计与前端反馈。
    """
    tk = (
        await session.execute(select(Token).where(Token.id == token_id))
    ).scalar_one_or_none()
    if tk is None:
        raise VangoghError("TOKEN_NOT_FOUND", "token 不存在", 404)
    packs = await _resolve_role_pack_ids(session, codes)
    target_ids = {p.id for p in packs}

    existing = (
        await session.execute(
            select(TokenRolePack).where(TokenRolePack.token_id == token_id)
        )
    ).scalars().all()
    existing_ids = {r.role_pack_id for r in existing}

    to_remove = [r for r in existing if r.role_pack_id not in target_ids]
    to_add = target_ids - existing_ids

    for r in to_remove:
        await session.delete(r)
    for pid in to_add:
        session.add(
            TokenRolePack(token_id=token_id, role_pack_id=pid, oa_ref=oa_ref)
        )
    await session.commit()
    return {
        "added": len(to_add),
        "removed": len(to_remove),
        "unchanged": len(existing_ids & target_ids),
    }


async def get_token_detail(session: AsyncSession, token_id: int) -> dict:
    tk = (
        await session.execute(select(Token).where(Token.id == token_id))
    ).scalar_one_or_none()
    if tk is None:
        raise VangoghError("TOKEN_NOT_FOUND", "token 不存在", 404)
    bindings = (
        await session.execute(
            select(
                TokenRolePack.role_pack_id,
                TokenRolePack.pinned_version,
                RolePack.code,
                RolePack.name,
                RolePack.current_version,
            )
            .join(RolePack, RolePack.id == TokenRolePack.role_pack_id)
            .where(TokenRolePack.token_id == token_id)
            .order_by(RolePack.code)
        )
    ).all()
    role_packs = [
        {
            "code": code,
            "name": name,
            "pinned_version": pinned,
            "current_version": current,
            "effective_version": pinned or current,
        }
        for _, pinned, code, name, current in bindings
    ]
    return {
        "id": tk.id,
        "user_label": tk.user_label,
        "status": tk.status,
        "expires_at": tk.expires_at,
        "oa_ref": tk.oa_ref,
        "created_at": tk.created_at,
        "role_pack_codes": [rp["code"] for rp in role_packs],
        "role_packs": role_packs,
    }
