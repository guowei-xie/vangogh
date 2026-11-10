"""后台飞书（Lark）OAuth 登录服务。

授权码流程（服务端）：
1. build_authorize_url()：拼飞书授权页 URL，state 用 HMAC(app_secret) 自签，携带回跳目标 + 时间戳，
   无需服务端存储；回调时 verify_state() 验签 + 校验新鲜度，防 CSRF / 开放重定向。
2. exchange_code()：app_access_token → 用 code 换 user_access_token → 拉 user_info，
   返回 {open_id, union_id, name, email}。
3. issue_session_token()：签发 kind='session' 的 admin_token，前端持有并逐请求 Bearer。

飞书 OpenAPI host 取自 [lark] host（config.lark_host），端点集中在本模块常量；具体 API 版本以飞书开放平台文档为准，联调时核对。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from datetime import datetime
from urllib.parse import urlencode

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.services import admin_tokens_svc
from vangogh.common.config import LarkCfg, get_config, lark_host
from vangogh.common.errors import VangoghError
from vangogh.common.timebase import now_utc as _now

_AUTHORIZE_PATH = "/open-apis/authen/v1/authorize"
_APP_TOKEN_PATH = "/open-apis/auth/v3/app_access_token/internal"
_OIDC_TOKEN_PATH = "/open-apis/authen/v1/oidc/access_token"
_USER_INFO_PATH = "/open-apis/authen/v1/user_info"

_STATE_TTL_SEC = 600  # state 10 分钟内有效，够走完一次扫码授权
_HTTP_TIMEOUT = 10.0


def _cfg() -> LarkCfg:
    return get_config().lark


def _require_enabled() -> LarkCfg:
    cfg = _cfg()
    if not cfg.enabled:
        raise VangoghError("LARK_LOGIN_DISABLED", "飞书登录未启用", 404)
    if not (cfg.app_id and cfg.app_secret and cfg.redirect_uri):
        raise VangoghError("LARK_LOGIN_MISCONFIGURED", "飞书登录配置不完整", 503)
    return cfg


# ---------------- state 自签 ----------------
def _sign(payload_b64: str, secret: str) -> str:
    return hmac.new(secret.encode(), payload_b64.encode(), hashlib.sha256).hexdigest()


def _make_state(redirect: str, secret: str) -> str:
    payload = {"r": redirect, "n": secrets.token_urlsafe(8), "ts": int(_now().timestamp())}
    raw = json.dumps(payload, separators=(",", ":")).encode()
    payload_b64 = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    return f"{payload_b64}.{_sign(payload_b64, secret)}"


def verify_state(state: str, secret: str) -> str:
    """验签 + 校验新鲜度，返回回跳目标（redirect）。任一失败抛 400。"""
    try:
        payload_b64, sig = state.split(".", 1)
    except ValueError:
        raise VangoghError("LARK_STATE_INVALID", "state 格式非法", 400) from None
    if not hmac.compare_digest(sig, _sign(payload_b64, secret)):
        raise VangoghError("LARK_STATE_INVALID", "state 校验失败", 400)
    try:
        pad = "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64 + pad))
    except Exception:
        raise VangoghError("LARK_STATE_INVALID", "state 解析失败", 400) from None
    if int(_now().timestamp()) - int(payload.get("ts", 0)) > _STATE_TTL_SEC:
        raise VangoghError("LARK_STATE_EXPIRED", "登录会话已过期，请重新发起", 400)
    return _safe_redirect(payload.get("r"))


def _safe_redirect(redirect: str | None) -> str:
    """只允许站内相对路径回跳，挡开放重定向（//host、http(s):// 一律退回 /admin）。"""
    if not redirect or not redirect.startswith("/") or redirect.startswith("//"):
        return "/admin"
    return redirect


def build_authorize_url(redirect: str) -> str:
    cfg = _require_enabled()
    state = _make_state(_safe_redirect(redirect), cfg.app_secret)
    query = urlencode(
        {
            "app_id": cfg.app_id,
            "redirect_uri": cfg.redirect_uri,
            "response_type": "code",
            "state": state,
        }
    )
    return f"{lark_host()}{_AUTHORIZE_PATH}?{query}"


# ---------------- code → user_info ----------------
async def _post_json(client: httpx.AsyncClient, path: str, *, headers=None, json_body=None) -> dict:
    resp = await client.post(f"{lark_host()}{path}", headers=headers, json=json_body)
    data = resp.json()
    if data.get("code") not in (0, None):
        raise VangoghError(
            "LARK_API_ERROR",
            f"飞书接口返回错误: {data.get('msg')}",
            502,
            {"lark_code": data.get("code"), "path": path},
        )
    return data


async def exchange_code(code: str) -> dict:
    """用授权 code 换飞书用户信息，返回 {open_id, union_id, name, email}。"""
    cfg = _require_enabled()
    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
        app_token_resp = await _post_json(
            client,
            _APP_TOKEN_PATH,
            json_body={"app_id": cfg.app_id, "app_secret": cfg.app_secret},
        )
        app_access_token = app_token_resp.get("app_access_token")
        if not app_access_token:
            raise VangoghError("LARK_API_ERROR", "未取得 app_access_token", 502)

        token_resp = await _post_json(
            client,
            _OIDC_TOKEN_PATH,
            headers={"Authorization": f"Bearer {app_access_token}"},
            json_body={"grant_type": "authorization_code", "code": code},
        )
        user_access_token = (token_resp.get("data") or token_resp).get("access_token")
        if not user_access_token:
            raise VangoghError("LARK_API_ERROR", "未取得 user_access_token", 502)

        info_resp = await client.get(
            f"{lark_host()}{_USER_INFO_PATH}",
            headers={"Authorization": f"Bearer {user_access_token}"},
        )
        info = info_resp.json()
        if info.get("code") not in (0, None):
            raise VangoghError(
                "LARK_API_ERROR", f"获取用户信息失败: {info.get('msg')}", 502
            )
        data = info.get("data") or info
    open_id = data.get("open_id")
    if not open_id:
        raise VangoghError("LARK_API_ERROR", "飞书用户信息缺少 open_id", 502)
    return {
        "open_id": open_id,
        "union_id": data.get("union_id"),
        "name": data.get("name") or data.get("en_name") or "飞书用户",
        "email": data.get("email") or data.get("enterprise_email"),
    }


# ---------------- 会话令牌 ----------------
async def issue_session_token(session: AsyncSession, admin_user_id: int) -> tuple[str, datetime]:
    """签发 kind='session' 的 admin_token，返回 (明文, 过期时刻)。"""
    return await admin_tokens_svc.issue_session_token(
        session,
        admin_user_id,
        ttl_days=_cfg().session_ttl_days,
        label="lark-login",
        created_by="lark_oauth",
    )
