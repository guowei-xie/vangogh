"""后台 RBAC 鉴权与权限网关。

登录通道（本地账号 / 飞书 OAuth，见 [auth] providers）只负责签发令牌；之后唯一鉴权路径是
Bearer admin-token：`Authorization: Bearer <token>` → 查 `vangogh_admin_tokens`（active + 未过期）
→ 载回 AdminUser（须 active）→ 聚合角色/权限。承载登录会话令牌（kind=session，本地登录与飞书
登录同一种）与运营技能个人访问令牌（kind=pat）。
超管 = 账号 `is_super=1`（本地部署的主路径，`vangogh-admin create-superuser` 创建），
或 `lark_open_id` 命中 `config.lark.super_open_ids`（仅飞书通道）。

`require_perm(*codes)` 工厂：超管 bypass；命中任意 code 通过；都缺则抛 PERMISSION_DENIED。

每次请求都要查 admin_token + join 权限，所以维护一个短 TTL 的进程内 principal 缓存，
key=token_hash，命中即跳过查库。TTL 60s 是「权限/撤销最长生效延迟」与「缓解热路径」的折中：
撤销令牌 / 禁用用户 / 改角色在最长 60s 内仍可能沿用旧 principal——可接受。
"""
from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from fastapi import Depends, Header, HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.auth import LAST_USED_THROTTLE_SEC, hash_token, is_expired
from vangogh.common.config import get_config
from vangogh.common.db import get_session
from vangogh.common.errors import AdminUserDisabled, PermissionDenied
from vangogh.common.models import (
    AdminRolePermission,
    AdminToken,
    AdminUser,
    AdminUserRole,
    RolePackOperator,
)
from vangogh.common.permissions import PERMISSION_CODES
from vangogh.common.timebase import now_db

_PRINCIPAL_CACHE_TTL_SEC = 60.0
# key=token_hash（sha256），缓存 Bearer 路径解析出的 principal。
_principal_cache: dict[str, tuple[float, AdminPrincipal]] = {}


@dataclass(frozen=True)
class AdminPrincipal:
    """单次请求中验证后的后台身份，一律经 Bearer 令牌（登录会话令牌 / PAT）解析回落表账号。
    is_super 为 True 的两种情形：账号 `is_super=1`，或其 `lark_open_id` 命中
    `config.lark.super_open_ids`（配置指定的超管，为准、不落库）；超管的 `permission_codes` 直接填全集。
    """

    username: str
    display_name: str
    is_super: bool
    permission_codes: frozenset[str]
    source: Literal["token"]
    user_id: int | None
    # 角色包 ↔ 运营 1:1 绑定（vangogh_role_pack_operators）；无绑定为 None。
    bound_role_pack_id: int | None = None

    def has_perm(self, code: str) -> bool:
        return self.is_super or code in self.permission_codes

    @property
    def scoped_role_pack_id(self) -> int | None:
        """反馈池/素材池的数据域：None=全量；非 None=仅该角色包。

        超管恒为全量；非超管有绑定则严格限本角色（即使另持全局 feedback.write 也受限）。
        """
        return None if self.is_super else self.bound_role_pack_id


def in_scope(role_pack_id: int | None, scope_role_pack_id: int | None) -> bool:
    """数据域比较规则的唯一权威定义：scope 为 None=全量放行；

    否则严格 `==`——role_pack_id 为 NULL 的老数据只有全量视角（超管/无绑定管理员）可见。
    范围外对象由调用方统一按 404 处理（防枚举）。
    """
    return scope_role_pack_id is None or role_pack_id == scope_role_pack_id


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="认证失败",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _cache_get(token_hash: str) -> AdminPrincipal | None:
    entry = _principal_cache.get(token_hash)
    if entry is None:
        return None
    expires_at, principal = entry
    if expires_at < time.monotonic():
        _principal_cache.pop(token_hash, None)
        return None
    return principal


def _cache_put(token_hash: str, principal: AdminPrincipal) -> None:
    _principal_cache[token_hash] = (time.monotonic() + _PRINCIPAL_CACHE_TTL_SEC, principal)


async def aggregate_permissions(session: AsyncSession, user: AdminUser) -> frozenset[str]:
    """通过 admin_user_roles → admin_role_permissions 一次 join 拉取该账号的角色权限码。

    仅在非超管路径调用（超管由调用方直接填 PERMISSION_CODES 全集）。
    Bearer 请求路径与飞书卡片回调（lark_card_consumer）共用。
    """
    rows = (
        await session.execute(
            select(AdminRolePermission.permission_code)
            .join(
                AdminUserRole,
                AdminUserRole.role_id == AdminRolePermission.role_id,
            )
            .where(AdminUserRole.user_id == user.id)
        )
    ).scalars().all()
    return frozenset(rows)


def extract_bearer_or_none(authorization: str | None) -> str | None:
    """从 Authorization 头取 Bearer 明文；非 Bearer（含 Basic / 缺失）返回 None，交给下游路径。"""
    if not authorization:
        return None
    parts = authorization.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


async def _principal_from_token(session: AsyncSession, raw_token: str) -> AdminPrincipal:
    """Bearer admin-token → AdminPrincipal。存在性 → 状态 → 过期 → 账号有效 → 聚合权限。"""
    th = hash_token(raw_token)
    cached = _cache_get(th)
    if cached is not None:
        return cached

    tok = (
        await session.execute(select(AdminToken).where(AdminToken.token_hash == th))
    ).scalar_one_or_none()
    if tok is None or tok.status != "active":
        raise _unauthorized()
    # 两个基准不能混用（见 common/timebase）：expires_at 由
    # admin_tokens_svc 用 now_utc() 算出来，判过期同基准（is_expired）。下面 last_used_at /
    # last_login_at 的写入要与同表 created_at（server_default=func.now()）对得上，
    # 走 DB 基准。此前这两件事共用一个 UTC 的 now，于是「签发后 8 小时内用过」的行
    # 会出现 last_used_at < created_at 倒挂——网关侧同类问题已先行修正。
    if is_expired(tok.expires_at):
        raise _unauthorized()

    user = (
        await session.execute(select(AdminUser).where(AdminUser.id == tok.admin_user_id))
    ).scalar_one_or_none()
    if user is None:
        raise _unauthorized()
    if user.status != "active":
        raise AdminUserDisabled()

    # 超管判定：账号 is_super=1，或 lark_open_id 命中 config.lark.super_open_ids（配置为准）。
    is_super = bool(user.is_super) or (
        bool(user.lark_open_id) and user.lark_open_id in get_config().lark.super_open_ids
    )
    perm_codes = PERMISSION_CODES if is_super else await aggregate_permissions(session, user)

    # 角色包运营绑定只影响非超管的数据域，超管路径省一次查库。
    bound_rp_id: int | None = None
    if not is_super:
        bound_rp_id = (
            await session.execute(
                select(RolePackOperator.role_pack_id).where(
                    RolePackOperator.admin_user_id == user.id
                )
            )
        ).scalar_one_or_none()

    # 粗采样更新 token.last_used_at + user.last_login_at（≥60s 才写）；不阻塞、失败不影响请求。
    # 这里不走 common.auth.touch_last_used：那个 helper 只更新一张表，而这两列必须在
    # 同一个事务里一起写（否则「令牌用过但账号没登录过」的中间态会被后台列表读到）。
    # 共用的是节流阈值与时间基准，不是那段 update。
    written_at = now_db()
    if (
        tok.last_used_at is None
        or (written_at - tok.last_used_at).total_seconds() > LAST_USED_THROTTLE_SEC
    ):
        try:
            await session.execute(
                update(AdminToken)
                .where(AdminToken.id == tok.id)
                .values(last_used_at=written_at)
            )
            await session.execute(
                update(AdminUser)
                .where(AdminUser.id == user.id)
                .values(last_login_at=written_at)
            )
            await session.commit()
        except Exception:
            await session.rollback()

    principal = AdminPrincipal(
        username=user.username,
        display_name=user.display_name,
        is_super=is_super,
        permission_codes=perm_codes,
        source="token",
        user_id=user.id,
        bound_role_pack_id=bound_rp_id,
    )
    _cache_put(th, principal)
    return principal


async def get_principal(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> AdminPrincipal:
    """解析 Bearer 令牌（登录会话令牌 / 运营技能 PAT）为 AdminPrincipal。
    所有后台路由都直接或间接依赖此函数。"""
    raw_token = extract_bearer_or_none(authorization)
    if raw_token is None:
        raise _unauthorized()
    return await _principal_from_token(session, raw_token)


def invalidate_principal_cache(username: str | None = None) -> None:
    """权限/状态变更后调用，清掉受影响 principal 的缓存（缓存按 token_hash 存，按 username 命中值清除）。

    `username=None` 清空整张表（用于角色权限变更等可能影响多人的写动作）。
    """
    if username is None:
        _principal_cache.clear()
        return
    for key, entry in list(_principal_cache.items()):
        if entry[1].username == username:
            _principal_cache.pop(key, None)


def invalidate_token_cache(token_hash: str) -> None:
    """撤销 / 改期单个令牌后调用，立即清掉其缓存（否则最长 60s 内旧 principal 仍有效）。"""
    _principal_cache.pop(token_hash, None)


def require_perm(*codes: str) -> Callable[..., Awaitable[AdminPrincipal]]:
    """生成一个 FastAPI 依赖，要求 principal 命中任意一个传入权限码。

    超管（config / DB.is_super=1）一律放行。
    """
    if not codes:
        raise ValueError("require_perm 至少需要一个权限码")

    async def _dep(principal: AdminPrincipal = Depends(get_principal)) -> AdminPrincipal:
        if principal.is_super:
            return principal
        if any(c in principal.permission_codes for c in codes):
            return principal
        raise PermissionDenied(
            required=list(codes),
            have=sorted(principal.permission_codes),
        )

    return _dep


__all__ = [
    "AdminPrincipal",
    "aggregate_permissions",
    "extract_bearer_or_none",
    "get_principal",
    "in_scope",
    "invalidate_principal_cache",
    "invalidate_token_cache",
    "require_perm",
]
