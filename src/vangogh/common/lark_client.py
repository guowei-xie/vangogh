"""飞书 IM OpenAPI 客户端（发卡片 / 更新卡片）。

与 admin/services/lark_oauth_svc.py 同风格：httpx 手写、不依赖 lark-oapi SDK——
gateway 进程也要发卡片，保持纯 async 且不引入同步 SDK 栈。凭据复用 [lark] 配置。

tenant_access_token 进程内缓存：token 有效期 2h，过期前 _TOKEN_REFRESH_AHEAD_SEC
主动刷新；asyncio.Lock 防并发重复取 token。
"""
from __future__ import annotations

import asyncio
import json
import time

import httpx

from vangogh.common.config import get_config, lark_host
from vangogh.common.errors import VangoghError

_TENANT_TOKEN_PATH = "/open-apis/auth/v3/tenant_access_token/internal"
_MESSAGES_PATH = "/open-apis/im/v1/messages"

_TOKEN_REFRESH_AHEAD_SEC = 300

# (token, 失效时刻 time.monotonic())；进程内共享
_token_cache: tuple[str, float] | None = None
_token_lock = asyncio.Lock()


def _timeout() -> float:
    return get_config().lark_notify.send_timeout_sec


def _raise_on_lark_error(data: dict, path: str) -> None:
    if data.get("code") not in (0, None):
        raise VangoghError(
            "LARK_API_ERROR",
            f"飞书接口返回错误: {data.get('msg')}",
            502,
            {"lark_code": data.get("code"), "path": path},
        )


async def get_tenant_access_token() -> str:
    global _token_cache
    async with _token_lock:
        now = time.monotonic()
        if _token_cache is not None and _token_cache[1] > now:
            return _token_cache[0]
        cfg = get_config().lark
        async with httpx.AsyncClient(timeout=_timeout()) as client:
            resp = await client.post(
                f"{lark_host()}{_TENANT_TOKEN_PATH}",
                json={"app_id": cfg.app_id, "app_secret": cfg.app_secret},
            )
            data = resp.json()
        _raise_on_lark_error(data, _TENANT_TOKEN_PATH)
        token = data.get("tenant_access_token")
        if not token:
            raise VangoghError("LARK_API_ERROR", "未取得 tenant_access_token", 502)
        expire = int(data.get("expire") or 7200)
        _token_cache = (token, now + max(60, expire - _TOKEN_REFRESH_AHEAD_SEC))
        return token


async def send_card(open_id: str, card: dict) -> str:
    """向单个用户发送交互卡片，返回 message_id（om_*）。"""
    token = await get_tenant_access_token()
    async with httpx.AsyncClient(timeout=_timeout()) as client:
        resp = await client.post(
            f"{lark_host()}{_MESSAGES_PATH}",
            params={"receive_id_type": "open_id"},
            headers={"Authorization": f"Bearer {token}"},
            json={
                "receive_id": open_id,
                "msg_type": "interactive",
                "content": json.dumps(card, ensure_ascii=False),
            },
        )
        data = resp.json()
    _raise_on_lark_error(data, _MESSAGES_PATH)
    message_id = (data.get("data") or {}).get("message_id")
    if not message_id:
        raise VangoghError("LARK_API_ERROR", "发送卡片未返回 message_id", 502)
    return message_id


async def patch_card(message_id: str, card: dict) -> None:
    """整体替换已发出卡片的内容（14 天内有效，卡片须 update_multi=true）。"""
    token = await get_tenant_access_token()
    path = f"{_MESSAGES_PATH}/{message_id}"
    async with httpx.AsyncClient(timeout=_timeout()) as client:
        resp = await client.patch(
            f"{lark_host()}{path}",
            headers={"Authorization": f"Bearer {token}"},
            json={"content": json.dumps(card, ensure_ascii=False)},
        )
        data = resp.json()
    _raise_on_lark_error(data, path)


def _reset_token_cache_for_tests() -> None:
    global _token_cache
    _token_cache = None
