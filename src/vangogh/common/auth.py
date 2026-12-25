"""Token 鉴权与生成。"""
from __future__ import annotations

import base64
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.errors import RoleNotGranted, TokenInvalid
from vangogh.common.hashing import sha256_hex
from vangogh.common.models import RolePack, Token, TokenRolePack
from vangogh.common.timebase import now_db, now_utc


def generate_token() -> str:
    """32 字节随机 → base64url，约 43 字符。"""
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()


def hash_token(plain: str) -> str:
    # 数据库仅存哈希，明文 token 不落盘，泄露数据库也无法反查原始凭据
    return sha256_hex(plain)


# last_used_at 粗采样间隔：高频调用下没必要每次都写库，60s 精度足够做闲置盘点。
# 公开给 admin/auth.py 复用——后台那条热路径写的是另外两张表的同语义列，此前自带
# 一个手写的 timedelta(seconds=60)，两个 60 各写一份。
LAST_USED_THROTTLE_SEC = 60


async def touch_last_used(
    session: AsyncSession,
    model: Any,
    row_id: int,
    last_used_at: datetime | None,
    now: datetime | None = None,
    *,
    track_first_use: bool = False,
) -> None:
    """粗采样刷新凭据的 ``last_used_at``（距上次写入超过 60s 才落库）。

    客户端 token、数据应用 API key 走的是同一套语义，此前各写了一份且行为已经
    分叉（一份写失败会把整个鉴权请求带崩）。这里统一成「失败只回滚、绝不影响
    鉴权」——记录最近使用时间是旁路账目，不该有能力拒绝一个合法请求。

    ``now`` 默认取 :func:`~vangogh.common.timebase.now_db`，**不由调用方选基准**：
    这个函数写的两列（``last_used_at`` / ``first_used_at``）按定义必须与
    ``audit_log.ts`` 对得上，只有一个正确答案。让每个调用方各自传一次，等于在每个
    调用点重新开放一次选错的机会——而结构闸门只禁裸 ``datetime.now()``，传错一个
    ``now_utc()`` 它一样放过。留 ``now`` 形参只为让单测能注入固定时间。

    ``track_first_use`` 顺带把 ``first_used_at`` 写死一次（只有 Token 有这一列，
    所以由调用方显式声明而不是在这里猜模型有没有该字段）。用 SQL 侧的 COALESCE
    而不是先读后写：值只写第一次，且不会因为并发鉴权而被覆盖。首次调用时
    ``last_used_at`` 必为 NULL，所以一定不会被上面的节流拦掉。
    """
    now = now if now is not None else now_db()
    if (
        last_used_at is not None
        and (now - last_used_at).total_seconds() <= LAST_USED_THROTTLE_SEC
    ):
        return
    values: dict[str, Any] = {"last_used_at": now}
    if track_first_use:
        values["first_used_at"] = func.coalesce(model.first_used_at, now)
    try:
        await session.execute(update(model).where(model.id == row_id).values(**values))
        await session.commit()
    except Exception:  # noqa: BLE001
        await session.rollback()


@dataclass(frozen=True)
class TokenCtx:
    """单次请求中携带的已验证身份上下文，传递给后续所有业务层。"""
    token_id: int
    token_hash: str
    user_label: str
    role_pack_ids: frozenset[int]  # 该 token 被授权的全部角色包 id 集合

    @property
    def actor_label(self) -> str:
        """写入业务行的可读身份，由服务端从已验证 token 推出，不可伪造
        （与客户端自报的 agent_label 相对）。

        user_label 在 tokens 表上是 NOT NULL，兜底只为空串——签发接口没有 min_length。
        """
        return self.user_label or f"token:{self.token_hash[:8]}"


def extract_bearer(authorization_header: str | None) -> str:
    """从 Authorization 头中提取 Bearer token 明文，格式错误即抛 TokenInvalid。"""
    if not authorization_header:
        raise TokenInvalid("缺少 Authorization 头")
    parts = authorization_header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise TokenInvalid("Authorization 必须为 Bearer <token>")
    token = parts[1].strip()
    if not token:
        raise TokenInvalid("token 为空")
    return token


def is_expired(expires_at: datetime | None, now: datetime | None = None) -> bool:
    """凭据是否已过期（``expires_at`` 为 NULL = 永不过期）。

    基准固定为 :func:`~vangogh.common.timebase.now_utc`：``expires_at`` 由签发方用
    ``now_utc() + delta`` 算出，判过期必须同基准，不由调用方选。``now`` 形参只为
    让单测注入固定时间（同 :func:`touch_last_used`）。
    """
    return expires_at is not None and expires_at <= (now if now is not None else now_utc())


async def authenticate(session: AsyncSession, raw_token: str) -> TokenCtx:
    """三阶段校验：存在性 → 状态 → 过期时间，任一失败抛 TokenInvalid。"""
    th = hash_token(raw_token)
    row = (
        await session.execute(select(Token).where(Token.token_hash == th))
    ).scalar_one_or_none()
    if row is None:
        raise TokenInvalid()
    if row.status != "active":
        # revoked/expired 状态的 token 不允许使用，即使时间未到
        raise TokenInvalid(f"token 状态={row.status}")
    # 两个基准不能混用（见 common/timebase）：判过期走 now_utc()（内置在 is_expired 里）；
    # last_used_at / first_used_at 要与 audit_log.ts 对得上，走 DB 基准——那个选择内置在
    # touch_last_used 里，这里不必也不该再传一次。此前两处共用一个 UTC 的 now，于是
    # first_used_at 被写成 UTC，而 0034 的回填取自 CST 的 MIN(ts)——同一列新旧两副面孔。
    if is_expired(row.expires_at):
        raise TokenInvalid("token 已过期")

    # 供后台盘点闲置 token；写失败不影响鉴权。
    await touch_last_used(
        session, Token, row.id, row.last_used_at, track_first_use=True
    )

    # 一次性加载该 token 所有角色绑定，避免每次工具调用都单独查询
    bindings = (
        await session.execute(
            select(TokenRolePack.role_pack_id).where(TokenRolePack.token_id == row.id)
        )
    ).scalars().all()

    return TokenCtx(
        token_id=row.id,
        token_hash=row.token_hash,
        user_label=row.user_label,
        role_pack_ids=frozenset(bindings),
    )


async def resolve_role(
    session: AsyncSession, ctx: TokenCtx, role_code: str
) -> RolePack:
    """校验 role_code 已绑定到该 token，并返回 RolePack。

    双重校验：角色必须存在 AND 必须在 ctx.role_pack_ids 中，
    防止猜 role_code 横向越权访问其他角色的数据。
    """
    row = (
        await session.execute(
            select(RolePack)
            .where(RolePack.code == role_code)
            .where(RolePack.status == "active")
        )
    ).scalar_one_or_none()
    if row is None or row.id not in ctx.role_pack_ids:
        # 列出可用角色：模型多半是把编码写错了（大小写、- 与 _），看到正确清单就能改对
        available: list[str] = []
        if ctx.role_pack_ids:
            available = sorted(
                (
                    await session.execute(
                        select(RolePack.code)
                        .where(RolePack.id.in_(ctx.role_pack_ids))
                        .where(RolePack.status == "active")
                    )
                ).scalars().all()
            )
        raise RoleNotGranted(role_code, available)
    return row
