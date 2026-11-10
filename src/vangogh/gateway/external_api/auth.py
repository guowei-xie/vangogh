"""数据应用 API key 鉴权。

明文格式 ``dak_<43 字符 base64url>``；库中只存 SHA256。
主用 ``Authorization: Bearer dak_...``（HTTP 标准、代理生态默认打码），
同时接受 ``X-API-Key`` 头作为别名（传统系统集成习惯）。
"""
from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, Header
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.auth import extract_bearer, hash_token, touch_last_used
from vangogh.common.db import get_session
from vangogh.common.errors import ApiKeyInvalid, DataAppDisabled, TokenInvalid
from vangogh.common.models import DataApp, DataAppApiKey
from vangogh.common.timebase import now_utc
from vangogh.gateway.rate_limit import check_app_rate


@dataclass(frozen=True)
class ApiKeyCtx:
    """一次对外取数请求的已验证身份上下文。"""

    app_id: int
    app_code: str
    key_id: int
    key_hash: str
    key_prefix: str
    allow_free_sql: bool
    rate_per_second: int | None
    rate_per_minute: int | None

    def audit_details(self) -> dict[str, str]:
        return {"app_code": self.app_code, "key_prefix": self.key_prefix}


async def authenticate_api_key(session: AsyncSession, raw_key: str) -> ApiKeyCtx:
    """校验链：key 存在 → key active → key 未过期 → app active。

    key 层失败一律 401 API_KEY_INVALID（不区分不存在/吊销/过期，避免探测）；
    app 停用返回 403 DATA_APP_DISABLED（key 有效，调用方应联系运营）。
    key 与 app 一次 JOIN 取回——这是所有 /api/v1 请求的前置守卫，省一次往返。
    """
    kh = hash_token(raw_key)
    pair = (
        await session.execute(
            select(DataAppApiKey, DataApp)
            .join(DataApp, DataApp.id == DataAppApiKey.app_id)
            .where(DataAppApiKey.key_hash == kh)
        )
    ).first()
    if pair is None:
        raise ApiKeyInvalid()
    row, app = pair
    if row.status != "active":
        raise ApiKeyInvalid()
    # 与 common/auth.authenticate 同一个理由（见 common/timebase）：expires_at 是
    # Python 侧基准，last_used_at 要与 audit_log.ts 对得上，两者不能共用一个 now。
    # last_used_at 的基准由 touch_last_used 内置，这里只管 expires_at 这一侧。
    if row.expires_at is not None and row.expires_at <= now_utc():
        raise ApiKeyInvalid()
    if app.status != "active":
        raise DataAppDisabled(app.code)

    await touch_last_used(session, DataAppApiKey, row.id, row.last_used_at)

    return ApiKeyCtx(
        app_id=app.id,
        app_code=app.code,
        key_id=row.id,
        key_hash=row.key_hash,
        key_prefix=row.key_prefix,
        allow_free_sql=app.allow_free_sql,
        rate_per_second=app.rate_per_second,
        rate_per_minute=app.rate_per_minute,
    )


def _extract_raw_key(
    x_api_key: str | None, authorization: str | None
) -> str:
    if x_api_key and x_api_key.strip():
        return x_api_key.strip()
    try:
        return extract_bearer(authorization)
    except TokenInvalid as exc:  # 对外通道统一为 API_KEY_INVALID；其他异常按系统错误上抛
        raise ApiKeyInvalid("缺少凭证：请用 Authorization: Bearer <key> 或 X-API-Key 头") from exc


async def api_auth_dep(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> tuple[ApiKeyCtx, AsyncSession]:
    """FastAPI 依赖：鉴权 + 应用级限流，作为所有 /api/v1 路由的前置守卫。

    与 gateway 的 _auth_dep 同款约定：返回 (ctx, session) 元组供路由解包；
    限流在鉴权成功后执行，避免无效 key 消耗应用限流计数。
    """
    raw = _extract_raw_key(x_api_key, authorization)
    ctx = await authenticate_api_key(session, raw)
    check_app_rate(ctx.app_id, ctx.rate_per_second, ctx.rate_per_minute)
    return ctx, session
