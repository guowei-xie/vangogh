"""后台用户管理服务。

职责边界：
- 两种开通方式：本地账号由管理员 create_local_user 手动建（带初始密码），飞书账号由首登
  upsert_by_lark 自动建号（无角色、待超管授权）。首个超管由 CLI `vangogh-admin create-superuser` 建。
- 本地账号的密码只存 scrypt 哈希（common.passwords）；reset_password 改密后撤销其全部登录会话。
- PATCH 时 role_codes 是「提供则全量替换」语义；不提供则保留。
- 自锁守护：principal 不能禁用自己 / 收回自己的 is_super，路由层调用前已知 principal.user_id。
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Literal

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import invalidate_principal_cache
from vangogh.admin.services import admin_tokens_svc, role_pack_operator_svc
from vangogh.common.errors import VangoghError
from vangogh.common.models import (
    AdminRole,
    AdminRolePermission,
    AdminUser,
    AdminUserRole,
)
from vangogh.common.passwords import hash_password, validate_password_policy
from vangogh.common.permissions import PERMISSION_CODES

AdminUserStatus = Literal["active", "disabled"]
_STATUS_DISABLED: AdminUserStatus = "disabled"
_STATUS_ACTIVE: AdminUserStatus = "active"


async def _resolve_role_ids(session: AsyncSession, role_codes: Iterable[str]) -> list[int]:
    codes = list(dict.fromkeys(role_codes))  # 去重保序
    if not codes:
        return []
    rows = (
        await session.execute(
            select(AdminRole.id, AdminRole.code).where(AdminRole.code.in_(codes))
        )
    ).all()
    found = {code: rid for rid, code in rows}
    missing = [c for c in codes if c not in found]
    if missing:
        raise VangoghError("ADMIN_ROLE_NOT_FOUND", f"角色不存在: {missing}", 404, {"missing": missing})
    return [found[c] for c in codes]


async def _load_role_codes_by_user(session: AsyncSession, user_ids: list[int]) -> dict[int, list[str]]:
    if not user_ids:
        return {}
    rows = (
        await session.execute(
            select(AdminUserRole.user_id, AdminRole.code)
            .join(AdminRole, AdminRole.id == AdminUserRole.role_id)
            .where(AdminUserRole.user_id.in_(user_ids))
        )
    ).all()
    out: dict[int, list[str]] = {uid: [] for uid in user_ids}
    for uid, code in rows:
        out[uid].append(code)
    for uid in out:
        out[uid].sort()
    return out


async def _load_user_roles_and_perms(
    session: AsyncSession, user: AdminUser
) -> tuple[list[str], list[str]]:
    """一次 join 同时取回某用户的角色 code 列表与权限码集合。

    is_super 用户直接返回全量权限码，并跳过 join。
    """
    if user.is_super:
        # 即便 is_super，仍要展示其手工绑定的角色（如果有）便于追溯。
        codes_map = await _load_role_codes_by_user(session, [user.id])
        return codes_map.get(user.id, []), sorted(PERMISSION_CODES)

    rows = (
        await session.execute(
            select(AdminRole.code, AdminRolePermission.permission_code)
            .select_from(AdminUserRole)
            .join(AdminRole, AdminRole.id == AdminUserRole.role_id)
            .join(
                AdminRolePermission,
                AdminRolePermission.role_id == AdminUserRole.role_id,
                isouter=True,
            )
            .where(AdminUserRole.user_id == user.id)
        )
    ).all()
    role_codes: set[str] = set()
    perm_codes: set[str] = set()
    for role_code, perm in rows:
        role_codes.add(role_code)
        # 过滤已下线权限码的残留行，与 admin_role_svc._perm_codes_of_role 同口径
        if perm is not None and perm in PERMISSION_CODES:
            perm_codes.add(perm)
    return sorted(role_codes), sorted(perm_codes)


def _assert_not_self_lockout(
    operator_user_id: int | None,
    target_user: AdminUser,
    *,
    new_status: str | None = None,
    new_is_super: bool | None = None,
) -> None:
    """阻止 principal 在同一请求里禁用自己或收回自己的超管。"""
    if operator_user_id is None or operator_user_id != target_user.id:
        return
    if new_status == _STATUS_DISABLED:
        raise VangoghError("ADMIN_SELF_LOCKOUT", "不允许禁用当前登录账号", 409)
    if new_is_super is False and bool(target_user.is_super):
        raise VangoghError("ADMIN_SELF_LOCKOUT", "不允许收回当前登录账号的超级管理员", 409)


_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{3,64}$")


def _check_password(password: str) -> None:
    try:
        validate_password_policy(password)
    except ValueError as e:
        raise VangoghError("ADMIN_PASSWORD_WEAK", str(e), 422) from None


async def create_local_user(
    session: AsyncSession,
    *,
    username: str,
    password: str,
    display_name: str | None,
    is_super: bool = False,
    role_codes: list[str] | None = None,
    operator: str,
) -> AdminUser:
    """手动建本地账号（用户名 + 初始密码）。username 冲突 409；角色不存在 404。"""
    username = username.strip()
    if not _USERNAME_RE.match(username):
        raise VangoghError(
            "ADMIN_USERNAME_INVALID", "用户名须为 3~64 位字母、数字或 _ . -", 422
        )
    _check_password(password)
    role_ids = await _resolve_role_ids(session, role_codes or [])
    user = AdminUser(
        username=username,
        password_hash=hash_password(password),
        display_name=(display_name or "").strip() or username,
        is_super=1 if is_super else 0,
        status=_STATUS_ACTIVE,
        created_by=operator,
    )
    session.add(user)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise VangoghError("ADMIN_USERNAME_EXISTS", "用户名已存在", 409) from None
    for rid in role_ids:
        session.add(AdminUserRole(user_id=user.id, role_id=rid, granted_by=operator))
    await session.commit()
    # created_at / updated_at 是 server_default，提交后需显式载回，否则后续读取会在异步会话里触发懒加载。
    await session.refresh(user)
    return user


async def reset_password(
    session: AsyncSession, *, user_id: int, password: str
) -> dict:
    """设置 / 重置账号的本地登录密码，并撤销其全部登录会话（PAT 不受影响）。

    飞书账号设置密码后也可走本地登录（两种通道解析回同一个账号）。
    """
    _check_password(password)
    user = await session.get(AdminUser, user_id)
    if user is None:
        raise VangoghError("ADMIN_USER_NOT_FOUND", "后台用户不存在", 404)
    user.password_hash = hash_password(password)
    revoked = await admin_tokens_svc.revoke_user_sessions(session, user.id)
    await session.commit()
    invalidate_principal_cache(user.username)
    return {"id": user.id, "revoked_sessions": revoked}


async def upsert_by_lark(
    session: AsyncSession,
    *,
    open_id: str,
    union_id: str | None,
    email: str | None,
    display_name: str,
) -> AdminUser:
    """飞书登录入口：按 lark_open_id 查账号，命中即用，未命中则自动建号（无角色、待授权）。

    命中已停用账号则抛错，禁止登录。自动建号的 username 由飞书身份派生并保证唯一。
    """
    user = (
        await session.execute(
            select(AdminUser).where(AdminUser.lark_open_id == open_id)
        )
    ).scalar_one_or_none()
    if user is not None:
        if user.status != "active":
            raise VangoghError("ADMIN_USER_DISABLED", "该账号已停用，请联系管理员", 403)
        # 刷新展示名 / 补全 union_id / email（飞书侧可能变更）。
        user.display_name = display_name or user.display_name
        if union_id and not user.lark_union_id:
            user.lark_union_id = union_id
        if email and not user.lark_email:
            user.lark_email = email
        await session.commit()
        return user

    username = await _derive_unique_username(session, email=email, open_id=open_id)
    user = AdminUser(
        username=username,
        password_hash=None,
        display_name=display_name or username,
        lark_open_id=open_id,
        lark_union_id=union_id or None,
        lark_email=email or None,
        is_super=0,
        status=_STATUS_ACTIVE,
        created_by="lark_oauth",
    )
    session.add(user)
    try:
        await session.commit()
    except IntegrityError:
        # 并发首登同一 open_id：回滚后按 open_id 重查，返回赢家那行。
        await session.rollback()
        user = (
            await session.execute(
                select(AdminUser).where(AdminUser.lark_open_id == open_id)
            )
        ).scalar_one_or_none()
        if user is None:
            raise
    return user


async def _derive_unique_username(
    session: AsyncSession, *, email: str | None, open_id: str
) -> str:
    """从飞书身份派生一个唯一、合规（^[A-Za-z0-9_.\\-]+$，≤64）的 username。

    优先邮箱 local part；冲突或不可用时退化到 lark_<open_id 尾段>，再冲突则加数字后缀。
    """
    def _sanitize(s: str) -> str:
        s = re.sub(r"[^A-Za-z0-9_.\-]", "_", s).strip("_")
        return s[:56]  # 留出后缀空间

    base = ""
    if email and "@" in email:
        base = _sanitize(email.split("@", 1)[0])
    if not base:
        base = "lark_" + re.sub(r"[^A-Za-z0-9]", "", open_id)[-12:]
    if len(base) < 3:
        base = (base + "_lark")[:56]

    candidate = base
    suffix = 0
    while True:
        exists = (
            await session.execute(
                select(AdminUser.id).where(AdminUser.username == candidate)
            )
        ).scalar_one_or_none()
        if exists is None:
            return candidate
        suffix += 1
        candidate = f"{base}_{suffix}"


async def list_users(
    session: AsyncSession,
    *,
    archived: bool | None = None,
) -> list[dict]:
    stmt = select(AdminUser).order_by(AdminUser.id)
    # None / False = 只看在用（status=active）；True = 只看已停用。
    if archived is True:
        stmt = stmt.where(AdminUser.status == "disabled")
    else:
        stmt = stmt.where(AdminUser.status == "active")
    rows = (await session.execute(stmt)).scalars().all()
    code_map = await _load_role_codes_by_user(session, [r.id for r in rows])
    binding_map = await role_pack_operator_svc.get_binding_by_user_ids(
        session, [r.id for r in rows]
    )
    return [
        {
            "id": r.id,
            "username": r.username,
            "display_name": r.display_name,
            "is_super": bool(r.is_super),
            "status": r.status,
            "role_codes": code_map.get(r.id, []),
            "bound_role_pack": binding_map.get(r.id),
            "lark_email": r.lark_email,
            "has_password": bool(getattr(r, "password_hash", None)),
            "last_login_at": r.last_login_at,
            "created_at": r.created_at,
            "created_by": r.created_by,
        }
        for r in rows
    ]


async def get_user(session: AsyncSession, user_id: int) -> dict:
    user = await session.get(AdminUser, user_id)
    if user is None:
        raise VangoghError("ADMIN_USER_NOT_FOUND", "后台用户不存在", 404)
    role_codes, perm_codes = await _load_user_roles_and_perms(session, user)
    binding_map = await role_pack_operator_svc.get_binding_by_user_ids(session, [user.id])
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "is_super": bool(user.is_super),
        "status": user.status,
        "role_codes": role_codes,
        "permission_codes": perm_codes,
        "bound_role_pack": binding_map.get(user.id),
        "lark_open_id": user.lark_open_id,
        "lark_email": user.lark_email,
        "has_password": bool(getattr(user, "password_hash", None)),
        "last_login_at": user.last_login_at,
        "created_at": user.created_at,
        "updated_at": user.updated_at,
        "created_by": user.created_by,
    }


async def patch_user(
    session: AsyncSession,
    *,
    user_id: int,
    display_name: str | None,
    is_super: bool | None,
    status: AdminUserStatus | None,
    role_codes: list[str] | None,
    operator_user_id: int | None,
    operator: str,
) -> dict:
    user = await session.get(AdminUser, user_id)
    if user is None:
        raise VangoghError("ADMIN_USER_NOT_FOUND", "后台用户不存在", 404)

    _assert_not_self_lockout(
        operator_user_id, user, new_status=status, new_is_super=is_super
    )

    if display_name is not None:
        user.display_name = display_name
    if is_super is not None:
        user.is_super = 1 if is_super else 0
    if status is not None:
        user.status = status

    if role_codes is not None:
        new_ids = set(await _resolve_role_ids(session, role_codes))
        # 有角色包绑定的账号强制保留内置「角色运营」角色（静默并入），
        # 防止全量替换 role_codes 时把自动挂载的权限摘掉，形成「绑定在、权限没了」的悬空态。
        bound = await role_pack_operator_svc.get_binding_by_user_ids(session, [user.id])
        if bound.get(user.id) is not None:
            builtin = await role_pack_operator_svc.ensure_builtin_role(session)
            new_ids.add(builtin.id)
        current = (
            await session.execute(
                select(AdminUserRole.role_id).where(AdminUserRole.user_id == user.id)
            )
        ).scalars().all()
        current_set = set(current)
        to_remove = current_set - new_ids
        to_add = new_ids - current_set
        if to_remove:
            await session.execute(
                delete(AdminUserRole)
                .where(AdminUserRole.user_id == user.id)
                .where(AdminUserRole.role_id.in_(to_remove))
            )
        for rid in to_add:
            session.add(AdminUserRole(user_id=user.id, role_id=rid, granted_by=operator))

    await session.commit()
    invalidate_principal_cache(user.username)
    return await get_user(session, user.id)


async def rebind_lark(
    session: AsyncSession, user_id: int, *, lark_open_id: str | None, lark_email: str | None
) -> dict:
    """重绑 / 解绑飞书身份。open_id=None 即解绑，之后该账号无法飞书登录。"""
    user = await session.get(AdminUser, user_id)
    if user is None:
        raise VangoghError("ADMIN_USER_NOT_FOUND", "后台用户不存在", 404)
    user.lark_open_id = lark_open_id or None
    user.lark_email = lark_email or None
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise VangoghError("ADMIN_LARK_ID_EXISTS", "该飞书身份已绑定到其他账号", 409) from None
    invalidate_principal_cache(user.username)
    return {"id": user.id, "lark_open_id": user.lark_open_id, "lark_email": user.lark_email}


async def set_status(
    session: AsyncSession,
    *,
    user_id: int,
    status: AdminUserStatus,
    operator_user_id: int | None,
) -> dict:
    user = await session.get(AdminUser, user_id)
    if user is None:
        raise VangoghError("ADMIN_USER_NOT_FOUND", "后台用户不存在", 404)
    _assert_not_self_lockout(operator_user_id, user, new_status=status)
    user.status = status
    await session.commit()
    invalidate_principal_cache(user.username)
    return {"id": user.id, "status": user.status}
