"""飞书（Lark）OAuth 登录路由（可选登录通道）+ 登出。

飞书登录仅在 [auth] providers 含 lark 且 [lark] enabled=true 时可用；本地账号登录见 auth_local。
均为登录流程本身，故不加 require_perm：
- GET  /auth/lark/status   公开：飞书登录是否可用（兼容旧前端；新前端用 /auth/status）
- GET  /auth/lark/login    公开：302 跳飞书授权页
- GET  /auth/lark/callback 公开：飞书回调 → 换身份 → 自动建号/命中 → 签发会话令牌 → 302 回前端（fragment 带令牌）
- POST /auth/logout        持令牌：撤销当前会话令牌
"""
from __future__ import annotations

from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import RedirectResponse
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import extract_bearer_or_none, invalidate_token_cache
from vangogh.admin.services import admin_user_svc, lark_oauth_svc
from vangogh.common.auth import hash_token
from vangogh.common.config import enabled_auth_providers, get_config
from vangogh.common.db import get_session
from vangogh.common.errors import VangoghError
from vangogh.common.models import AdminToken

router = APIRouter(prefix="/auth", tags=["auth"])

# 后端 OAuth 回调路由相对前端 base 的固定后缀（见 [lark] redirect_uri 约定）。
_CALLBACK_SUFFIX = "/api/v1/auth/lark/callback"


def _login_callback_path() -> str:
    """前端接收登录令牌的落地路由（history 模式）。

    从 [lark] redirect_uri 的 path 去掉固定后缀反推前端 base，天然跟随
    子路径部署（如 /vangogh/admin）；反推失败回退 /admin。
    """
    path = urlsplit(get_config().lark.redirect_uri).path
    base = path[: -len(_CALLBACK_SUFFIX)] if path.endswith(_CALLBACK_SUFFIX) else "/admin"
    return f"{base}/login/callback"


def _lark_login_enabled() -> bool:
    return "lark" in enabled_auth_providers()


@router.get("/lark/status")
async def lark_status():
    return {"enabled": _lark_login_enabled()}


@router.get("/lark/login")
async def lark_login(redirect: str = Query(default="/admin")):
    if not _lark_login_enabled():
        raise VangoghError("LARK_LOGIN_DISABLED", "飞书登录未启用", 404)
    return RedirectResponse(lark_oauth_svc.build_authorize_url(redirect), status_code=302)


@router.get("/lark/callback")
async def lark_callback(
    code: str = Query(...),
    state: str = Query(...),
    session: AsyncSession = Depends(get_session),
):
    cfg = get_config().lark
    if not _lark_login_enabled():
        raise VangoghError("LARK_LOGIN_DISABLED", "飞书登录未启用", 404)
    redirect = lark_oauth_svc.verify_state(state, cfg.app_secret)

    info = await lark_oauth_svc.exchange_code(code)
    user = await admin_user_svc.upsert_by_lark(
        session,
        open_id=info["open_id"],
        union_id=info.get("union_id"),
        email=info.get("email"),
        display_name=info["name"],
    )
    raw, expires_at = await lark_oauth_svc.issue_session_token(session, user.id)

    # 令牌走 URL fragment（不进服务端日志 / Referer），前端落地页解析后存起来。
    fragment = urlencode(
        {"token": raw, "expires_at": expires_at.isoformat() + "Z", "redirect": redirect}
    )
    return RedirectResponse(f"{_login_callback_path()}#{fragment}", status_code=302)


@router.post("/logout")
async def logout(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
):
    """撤销当前 Bearer 会话令牌；非 Bearer / 无令牌时静默 no-op。"""
    raw = extract_bearer_or_none(authorization)
    if raw:
        th = hash_token(raw)
        tok = (
            await session.execute(select(AdminToken).where(AdminToken.token_hash == th))
        ).scalar_one_or_none()
        if tok is not None and tok.status == "active":
            await session.execute(
                update(AdminToken)
                .where(AdminToken.id == tok.id)
                .values(status="revoked", revoked_at=lark_oauth_svc._now())
            )
            await session.commit()
            invalidate_token_cache(th)
    return {"ok": True}
