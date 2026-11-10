"""后台登录通道状态 + 本地账号登录。

均为登录流程本身，故不加 require_perm：
- GET  /auth/status       公开：返回已启用的登录通道，前端据此渲染登录表单 / 飞书按钮
- POST /auth/local/login  公开：用户名 + 密码 → 签发会话令牌（与飞书登录同一种 kind=session 令牌）

失败一律返回同一个错误（AUTH_INVALID_CREDENTIALS / 401），不区分「用户不存在 / 密码错 /
账号停用 / 未设置密码」，并对不存在的用户也跑一次等价哈希，防用户名枚举。
同一「用户名 + 来源 IP」连续失败达阈值后在窗口期内直接拒绝（进程内计数，单实例够用）。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.services import admin_tokens_svc
from vangogh.common.config import enabled_auth_providers, get_config
from vangogh.common.db import get_session
from vangogh.common.errors import VangoghError
from vangogh.common.models import AdminUser
from vangogh.common.passwords import MAX_PASSWORD_LEN, burn_time, verify_password

router = APIRouter(prefix="/auth", tags=["auth"])

_MAX_FAILURES = 5
_LOCK_WINDOW_SEC = 300.0
# key=(username_lower, client_ip) → (首次失败时刻, 失败次数)
_failures: dict[tuple[str, str], tuple[float, int]] = {}


class LocalLoginReq(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LEN)


class LocalLoginResp(BaseModel):
    token: str
    expires_at: str


def _invalid() -> VangoghError:
    return VangoghError("AUTH_INVALID_CREDENTIALS", "用户名或密码错误", 401)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "-"


def _check_locked(key: tuple[str, str]) -> None:
    entry = _failures.get(key)
    if entry is None:
        return
    first_at, count = entry
    if time.monotonic() - first_at > _LOCK_WINDOW_SEC:
        _failures.pop(key, None)
        return
    if count >= _MAX_FAILURES:
        raise VangoghError(
            "AUTH_TOO_MANY_ATTEMPTS", "登录失败次数过多，请稍后再试", 429
        )


def _record_failure(key: tuple[str, str]) -> None:
    first_at, count = _failures.get(key, (time.monotonic(), 0))
    _failures[key] = (first_at, count + 1)


def reset_login_throttle() -> None:
    """测试用：清空失败计数。"""
    _failures.clear()


@router.get("/status")
async def auth_status() -> dict[str, list[str]]:
    return {"providers": enabled_auth_providers()}


@router.post("/local/login", response_model=LocalLoginResp)
async def local_login(
    req: LocalLoginReq,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> LocalLoginResp:
    if "local" not in enabled_auth_providers():
        raise VangoghError("LOCAL_LOGIN_DISABLED", "本地账号登录未启用", 404)

    key = (req.username.strip().lower(), _client_ip(request))
    _check_locked(key)

    user = (
        await session.execute(select(AdminUser).where(AdminUser.username == req.username.strip()))
    ).scalar_one_or_none()
    if user is None or not user.password_hash:
        burn_time(req.password)
        _record_failure(key)
        raise _invalid()
    if not verify_password(req.password, user.password_hash) or user.status != "active":
        _record_failure(key)
        raise _invalid()

    _failures.pop(key, None)
    raw, expires_at = await admin_tokens_svc.issue_session_token(
        session,
        user.id,
        ttl_days=get_config().auth.session_ttl_days,
        label="local-login",
        created_by="local_login",
    )
    # expires_at 是 naive UTC（见 common/timebase）：带上 Z，前端 Date.parse 才不会按本地时区误读。
    return LocalLoginResp(token=raw, expires_at=expires_at.isoformat() + "Z")
