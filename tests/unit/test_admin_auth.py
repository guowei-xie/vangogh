"""vangogh.admin.auth：principal 解析（Bearer 令牌，含 super_open_ids）与 require_perm 网关。

登录通道（本地账号 / 飞书）签发 Bearer 令牌后统一走本路径。超管 = DB is_super=1 或 config.lark.super_open_ids 命中。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy.sql.dml import Update

from vangogh.admin import auth as auth_mod
from vangogh.admin.auth import (
    AdminPrincipal,
    get_principal,
    require_perm,
)
from vangogh.common.auth import LAST_USED_THROTTLE_SEC
from vangogh.common.errors import VangoghError
from vangogh.common.permissions import PERMISSION_CODES
from vangogh.common.timebase import now_db, now_utc

_UNSET = object()


def _scalar_result(row):
    return SimpleNamespace(scalar_one_or_none=MagicMock(return_value=row))


def _scalars_result(rows):
    return SimpleNamespace(scalars=MagicMock(return_value=SimpleNamespace(all=MagicMock(return_value=rows))))


@pytest.fixture(autouse=True)
def _clear_cache():
    auth_mod._principal_cache.clear()
    yield
    auth_mod._principal_cache.clear()


@pytest.fixture
def cfg(monkeypatch, request):
    """config.lark.super_open_ids —— 用 @pytest.mark.parametrize 或 indirect 覆盖；默认空。"""
    supers = getattr(request, "param", [])
    fake = SimpleNamespace(lark=SimpleNamespace(super_open_ids=supers))
    monkeypatch.setattr(auth_mod, "get_config", lambda: fake)
    return fake


def _token_row(*, status="active", expires_at=None, user_id=7, last_used_at=_UNSET):
    return SimpleNamespace(
        id=1,
        token_hash="deadbeef",
        admin_user_id=user_id,
        kind="pat",
        status=status,
        expires_at=expires_at,
        # 默认设为当前，跳过粗采样更新写库分支。必须与写入基准一致（DB 时钟，见
        # common/timebase）——用 naive UTC 会差一个时区，节流失效、白写一次库。
        last_used_at=now_db() if last_used_at is _UNSET else last_used_at,
    )


def _user_row(*, status="active", is_super=0, user_id=7, lark_open_id=None):
    return SimpleNamespace(
        id=user_id,
        username="alice",
        display_name="Alice",
        is_super=is_super,
        status=status,
        lark_open_id=lark_open_id,
    )


# ---------------- 无 Bearer → 401 ----------------
async def test_missing_bearer_returns_401(cfg):
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=RuntimeError("DB should NOT be touched"))
    with pytest.raises(HTTPException) as ei:
        await get_principal(None, session)
    assert ei.value.status_code == 401
    session.execute.assert_not_called()


async def test_non_bearer_authorization_returns_401(cfg):
    session = AsyncMock()
    with pytest.raises(HTTPException) as ei:
        await get_principal("Basic dXNlcjpwYXNz", session)
    assert ei.value.status_code == 401


# ---------------- Bearer 令牌路径 ----------------
async def test_bearer_token_ok_resolves_db_user_with_perms(cfg):
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            _scalar_result(_token_row()),
            _scalar_result(_user_row(is_super=0)),
            _scalars_result(["feedback.read", "tokens.write"]),
            _scalar_result(None),  # 角色包运营绑定：无
        ]
    )
    principal = await get_principal("Bearer raw-token-xyz", session)
    assert principal.source == "token"
    assert principal.user_id == 7
    assert principal.is_super is False
    assert principal.permission_codes == frozenset({"feedback.read", "tokens.write"})
    assert principal.bound_role_pack_id is None
    assert principal.scoped_role_pack_id is None


async def test_bearer_token_with_operator_binding_carries_scope(cfg):
    """非超管有角色包绑定 → principal 携带 bound_role_pack_id，数据域限定该角色包。"""
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            _scalar_result(_token_row()),
            _scalar_result(_user_row(is_super=0)),
            _scalars_result(["feedback.read", "feedback.write"]),
            _scalar_result(42),  # 角色包运营绑定：role_pack_id=42
        ]
    )
    principal = await get_principal("Bearer raw", session)
    assert principal.bound_role_pack_id == 42
    # 即使持有全局 feedback.write，数据域仍限定绑定角色包。
    assert principal.scoped_role_pack_id == 42


async def test_super_principal_scope_is_none_even_if_bound():
    """超管 scoped_role_pack_id 恒为 None（超管路径也不查绑定表，见下方 side_effect 长度）。"""
    p = AdminPrincipal(
        username="s",
        display_name="s",
        is_super=True,
        permission_codes=PERMISSION_CODES,
        source="token",
        user_id=1,
        bound_role_pack_id=42,
    )
    assert p.scoped_role_pack_id is None


async def test_bearer_db_super_user_gets_all_perms(cfg):
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[_scalar_result(_token_row()), _scalar_result(_user_row(is_super=1))]
    )
    principal = await get_principal("Bearer raw", session)
    assert principal.is_super is True
    assert principal.permission_codes == PERMISSION_CODES


@pytest.mark.parametrize("cfg", [["ou_super_123"]], indirect=True)
async def test_bearer_open_id_in_super_open_ids_is_super(cfg):
    """账号 is_super=0，但 lark_open_id 命中 config.lark.super_open_ids → 超管 + 全集权限。"""
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            _scalar_result(_token_row()),
            _scalar_result(_user_row(is_super=0, lark_open_id="ou_super_123")),
        ]
    )
    principal = await get_principal("Bearer raw", session)
    assert principal.is_super is True
    assert principal.permission_codes == PERMISSION_CODES


@pytest.mark.parametrize("cfg", [["ou_other"]], indirect=True)
async def test_bearer_open_id_not_in_super_open_ids_not_super(cfg):
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            _scalar_result(_token_row()),
            _scalar_result(_user_row(is_super=0, lark_open_id="ou_super_123")),
            _scalars_result(["feedback.read"]),
            _scalar_result(None),  # 角色包运营绑定：无
        ]
    )
    principal = await get_principal("Bearer raw", session)
    assert principal.is_super is False
    assert principal.permission_codes == frozenset({"feedback.read"})


async def test_bearer_token_not_found_returns_401(cfg):
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[_scalar_result(None)])
    with pytest.raises(HTTPException) as ei:
        await get_principal("Bearer nope", session)
    assert ei.value.status_code == 401


async def test_bearer_token_revoked_returns_401(cfg):
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[_scalar_result(_token_row(status="revoked"))])
    with pytest.raises(HTTPException) as ei:
        await get_principal("Bearer x", session)
    assert ei.value.status_code == 401


async def test_bearer_token_expired_returns_401(cfg):
    session = AsyncMock()
    session.execute = AsyncMock(
        # expires_at 是 Python 侧基准（见 common/timebase），判过期走 now_utc。
        side_effect=[_scalar_result(_token_row(expires_at=now_utc() - timedelta(hours=1)))]
    )
    with pytest.raises(HTTPException) as ei:
        await get_principal("Bearer x", session)
    assert ei.value.status_code == 401


async def test_bearer_user_disabled_returns_403(cfg):
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[_scalar_result(_token_row()), _scalar_result(_user_row(status="disabled"))]
    )
    with pytest.raises(VangoghError) as ei:
        await get_principal("Bearer x", session)
    assert ei.value.code == "ADMIN_USER_DISABLED"
    assert ei.value.http_status == 403


# ---------------- principal 缓存 ----------------
def _ok_session():
    """普通用户令牌解析成功路径的 session mock：令牌 → 用户 → 权限 → 运营绑定四连查。"""
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            _scalar_result(_token_row()),
            _scalar_result(_user_row(is_super=0)),
            _scalars_result(["feedback.read"]),
            _scalar_result(None),  # 角色包运营绑定：无
        ]
    )
    return session


async def test_principal_cache_hit_skips_db(cfg):
    """同一令牌 60s 内第二次解析必须走缓存，不再查库。"""
    session = _ok_session()
    first = await get_principal("Bearer raw", session)

    session2 = AsyncMock()
    session2.execute = AsyncMock(side_effect=RuntimeError("cache miss 不应查库"))
    second = await get_principal("Bearer raw", session2)
    assert second is first
    session2.execute.assert_not_called()


async def test_invalidate_token_cache_forces_db_reload(cfg):
    """撤销令牌后清缓存，下次解析必须重新查库并看到 revoked → 401。"""
    from vangogh.common.auth import hash_token

    await get_principal("Bearer raw", _ok_session())

    auth_mod.invalidate_token_cache(hash_token("raw"))

    session2 = AsyncMock()
    session2.execute = AsyncMock(side_effect=[_scalar_result(_token_row(status="revoked"))])
    with pytest.raises(HTTPException) as ei:
        await get_principal("Bearer raw", session2)
    assert ei.value.status_code == 401


async def test_invalidate_principal_cache_by_username(cfg):
    """按用户名清缓存只影响该用户的条目；None 清空整表。"""
    await get_principal("Bearer raw", _ok_session())
    assert len(auth_mod._principal_cache) == 1

    auth_mod.invalidate_principal_cache("someone-else")
    assert len(auth_mod._principal_cache) == 1

    auth_mod.invalidate_principal_cache("alice")
    assert len(auth_mod._principal_cache) == 0


async def test_principal_cache_expires_after_ttl(cfg, monkeypatch):
    """TTL 过期后必须重新查库（用 monkeypatch 拨快 monotonic）。"""
    await get_principal("Bearer raw", _ok_session())

    real_monotonic = auth_mod.time.monotonic
    monkeypatch.setattr(
        auth_mod.time,
        "monotonic",
        lambda: real_monotonic() + auth_mod._PRINCIPAL_CACHE_TTL_SEC + 1,
    )
    session2 = _ok_session()
    principal = await get_principal("Bearer raw", session2)
    assert principal.username == "alice"
    assert session2.execute.await_count == 4


async def test_last_used_write_uses_db_time_base(cfg):
    """粗采样写入的 last_used_at / last_login_at 必须与同表 ``created_at`` 同基准。

    回归测试。此前这里与 ``expires_at`` 的判过期共用一个 naive UTC 的 ``now``，而两张
    表的 ``created_at`` 是 ``server_default=func.now()``（生产 CST）。令牌不可能在签发
    之前被使用，所以「签发后 8 小时内用过」的行会写出 ``last_used_at < created_at``
    的倒挂（网关侧同类问题已先行修正，这里防止在后台侧重演）。

    锁的是不变式而不是绝对值：断言写入值落在两次 ``now_db()`` 之间。UTC 环境下
    ``now_db() == now_utc()``、这条退化成恒真，CST 环境下则能抓住写成 UTC 的回退。
    """
    stale = now_db() - timedelta(seconds=LAST_USED_THROTTLE_SEC + 60)
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            _scalar_result(_token_row(last_used_at=stale)),
            _scalar_result(_user_row(is_super=0)),
            _scalars_result(["feedback.read"]),
            _scalar_result(None),  # 角色包运营绑定：无
            None,  # UPDATE admin_tokens.last_used_at
            None,  # UPDATE admin_users.last_login_at
        ]
    )

    before = now_db()
    await get_principal("Bearer raw", session)
    after = now_db()

    written: dict[str, object] = {}
    for call in session.execute.await_args_list:
        stmt = call.args[0]
        if isinstance(stmt, Update):
            written.update(
                {k: v for k, v in stmt.compile().params.items() if isinstance(v, datetime)}
            )

    assert set(written) == {"last_used_at", "last_login_at"}, written
    for col, value in written.items():
        assert before <= value <= after, f"{col} 不在 DB 基准的「现在」区间内：{value}"


# ---------------- require_perm ----------------
async def test_require_perm_super_bypass():
    principal = AdminPrincipal(
        username="alice",
        display_name="Alice",
        is_super=True,
        permission_codes=PERMISSION_CODES,
        source="token",
        user_id=7,
    )
    result = await require_perm("tokens.write")(principal)  # type: ignore[arg-type]
    assert result is principal


async def test_require_perm_denied_when_missing():
    principal = AdminPrincipal(
        username="bob",
        display_name="Bob",
        is_super=False,
        permission_codes=frozenset({"feedback.read"}),
        source="token",
        user_id=10,
    )
    with pytest.raises(VangoghError) as ei:
        await require_perm("tokens.write")(principal)  # type: ignore[arg-type]
    assert ei.value.code == "PERMISSION_DENIED"
    assert ei.value.http_status == 403


async def test_require_perm_matches_any_in_list():
    principal = AdminPrincipal(
        username="ops",
        display_name="Ops",
        is_super=False,
        permission_codes=frozenset({"feedback.read"}),
        source="token",
        user_id=11,
    )
    result = await require_perm("tokens.write", "feedback.read")(principal)  # type: ignore[arg-type]
    assert result is principal
