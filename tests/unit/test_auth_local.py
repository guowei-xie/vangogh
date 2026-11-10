"""本地账号登录：密码哈希、登录路由、provider 开关、建号 / 重置密码权限、create-superuser CLI。"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from vangogh.admin import cli
from vangogh.admin.auth import AdminPrincipal
from vangogh.admin.routes import admin_users as users_routes
from vangogh.admin.routes import auth_lark, auth_local
from vangogh.admin.schemas import (
    AdminUserCreateReq,
    AdminUserPatchReq,
    AdminUserResetPasswordReq,
)
from vangogh.admin.services import admin_user_svc
from vangogh.common.config import AppConfig, enabled_auth_providers
from vangogh.common.errors import PermissionDenied, VangoghError
from vangogh.common.passwords import (
    hash_password,
    validate_password_policy,
    verify_password,
)

PASSWORD = "correct-horse-1"
_HASH = hash_password(PASSWORD)


# ---------------- 密码哈希 ----------------
def test_hash_roundtrip_and_salted():
    h1, h2 = hash_password(PASSWORD), hash_password(PASSWORD)
    assert h1 != h2  # 随机盐
    assert h1.startswith("scrypt$")
    assert verify_password(PASSWORD, h1) and verify_password(PASSWORD, h2)
    assert not verify_password("wrong-password", h1)


@pytest.mark.parametrize("stored", [None, "", "garbage", "bcrypt$1$2$3$4$5", "scrypt$x$8$1$aa$bb"])
def test_verify_rejects_missing_or_malformed(stored):
    assert verify_password(PASSWORD, stored) is False


def test_password_policy():
    with pytest.raises(ValueError):
        validate_password_policy("short")
    with pytest.raises(ValueError):
        validate_password_policy("x" * 129)
    validate_password_policy("eight-ch")


# ---------------- provider 配置 ----------------
def test_default_provider_is_local_only():
    assert enabled_auth_providers(AppConfig()) == ["local"]


def test_lark_provider_requires_lark_enabled():
    cfg = AppConfig(auth={"providers": "local,lark"})
    assert enabled_auth_providers(cfg) == ["local"]
    cfg = AppConfig(auth={"providers": "local,lark"}, lark={"enabled": True})
    assert enabled_auth_providers(cfg) == ["local", "lark"]


def test_lark_enabled_alone_does_not_enable_lark_login():
    cfg = AppConfig(lark={"enabled": True})
    assert enabled_auth_providers(cfg) == ["local"]


def test_unknown_provider_rejected():
    with pytest.raises(ValidationError):
        AppConfig(auth={"providers": "local,ldap"})


def test_lark_host_configurable_and_trimmed():
    assert AppConfig().lark.host == "https://open.feishu.cn"
    assert AppConfig(lark={"host": "https://open.larksuite.com/"}).lark.host == (
        "https://open.larksuite.com"
    )


# ---------------- 登录路由 ----------------
@pytest.fixture
def providers(monkeypatch):
    state = {"providers": ["local"]}
    monkeypatch.setattr(auth_local, "enabled_auth_providers", lambda: state["providers"])
    monkeypatch.setattr(auth_lark, "enabled_auth_providers", lambda: state["providers"])
    monkeypatch.setattr(auth_local, "get_config", lambda: AppConfig())
    auth_local.reset_login_throttle()
    yield state
    auth_local.reset_login_throttle()


@pytest.fixture
def issued(monkeypatch):
    calls: list[dict] = []

    async def fake_issue(session, admin_user_id, *, ttl_days, label, created_by):
        calls.append({"user_id": admin_user_id, "ttl_days": ttl_days, "label": label})
        return "raw-token", datetime(2030, 1, 1)

    monkeypatch.setattr(auth_local.admin_tokens_svc, "issue_session_token", fake_issue)
    return calls


def _session_returning(user):
    result = MagicMock()
    result.scalar_one_or_none.return_value = user
    session = AsyncMock()
    session.execute.return_value = result
    return session


def _user(*, password_hash=_HASH, status="active", user_id=7):
    return SimpleNamespace(
        id=user_id, username="alice", password_hash=password_hash, status=status, is_super=0
    )


def _request(ip="10.0.0.9"):
    return SimpleNamespace(client=SimpleNamespace(host=ip))


async def test_status_lists_enabled_providers(providers):
    providers["providers"] = ["local", "lark"]
    assert await auth_local.auth_status() == {"providers": ["local", "lark"]}


async def test_local_login_success_issues_session_token(providers, issued):
    resp = await auth_local.local_login(
        auth_local.LocalLoginReq(username="alice", password=PASSWORD),
        _request(),
        session=_session_returning(_user()),
    )
    assert resp.token == "raw-token"
    assert resp.expires_at.endswith("Z")
    assert issued == [{"user_id": 7, "ttl_days": 7, "label": "local-login"}]


@pytest.mark.parametrize(
    "user",
    [
        None,  # 用户不存在
        _user(password_hash=None),  # 纯飞书账号，未设置密码
        _user(status="disabled"),  # 停用账号即使密码正确
    ],
)
async def test_local_login_failures_share_one_error(providers, issued, user):
    password = PASSWORD
    with pytest.raises(VangoghError) as ei:
        await auth_local.local_login(
            auth_local.LocalLoginReq(username="alice", password=password),
            _request(),
            session=_session_returning(user),
        )
    assert (ei.value.code, ei.value.http_status) == ("AUTH_INVALID_CREDENTIALS", 401)
    assert issued == []


async def test_local_login_wrong_password(providers, issued):
    with pytest.raises(VangoghError) as ei:
        await auth_local.local_login(
            auth_local.LocalLoginReq(username="alice", password="nope-nope"),
            _request(),
            session=_session_returning(_user()),
        )
    assert ei.value.code == "AUTH_INVALID_CREDENTIALS"


async def test_local_login_rejected_when_provider_disabled(providers, issued):
    providers["providers"] = ["lark"]
    with pytest.raises(VangoghError) as ei:
        await auth_local.local_login(
            auth_local.LocalLoginReq(username="alice", password=PASSWORD),
            _request(),
            session=_session_returning(_user()),
        )
    assert (ei.value.code, ei.value.http_status) == ("LOCAL_LOGIN_DISABLED", 404)


async def test_local_login_throttled_after_repeated_failures(providers, issued):
    req = auth_local.LocalLoginReq(username="alice", password="nope-nope")
    for _ in range(5):
        with pytest.raises(VangoghError):
            await auth_local.local_login(req, _request(), session=_session_returning(_user()))
    # 第 6 次即使密码正确也被挡
    with pytest.raises(VangoghError) as ei:
        await auth_local.local_login(
            auth_local.LocalLoginReq(username="alice", password=PASSWORD),
            _request(),
            session=_session_returning(_user()),
        )
    assert (ei.value.code, ei.value.http_status) == ("AUTH_TOO_MANY_ATTEMPTS", 429)
    # 别的来源 IP 不受影响
    resp = await auth_local.local_login(
        auth_local.LocalLoginReq(username="alice", password=PASSWORD),
        _request("10.0.0.10"),
        session=_session_returning(_user()),
    )
    assert resp.token == "raw-token"


async def test_lark_routes_follow_providers(providers):
    assert await auth_lark.lark_status() == {"enabled": False}
    with pytest.raises(VangoghError) as ei:
        await auth_lark.lark_login(redirect="/admin")
    assert ei.value.code == "LARK_LOGIN_DISABLED"
    providers["providers"] = ["local", "lark"]
    assert await auth_lark.lark_status() == {"enabled": True}


# ---------------- 建号 / 重置密码 ----------------
def _principal(*, is_super=False, perms=("admin_users.write",)) -> AdminPrincipal:
    return AdminPrincipal(
        username="ops",
        display_name="ops",
        is_super=is_super,
        permission_codes=frozenset(perms),
        source="token",
        user_id=1,
    )


async def test_route_requires_admin_users_write():
    dep = users_routes.require_perm("admin_users.write")
    with pytest.raises(PermissionDenied):
        await dep(principal=_principal(perms=("admin_users.read",)))


async def test_create_super_account_requires_super(monkeypatch):
    create = AsyncMock()
    monkeypatch.setattr(users_routes.admin_user_svc, "create_local_user", create)
    with pytest.raises(PermissionDenied):
        await users_routes.create_admin_user(
            AdminUserCreateReq(username="bob", password=PASSWORD, is_super=True),
            session=AsyncMock(),
            principal=_principal(),
        )
    create.assert_not_awaited()


async def test_create_normal_account_with_write_perm(monkeypatch):
    create = AsyncMock(return_value=SimpleNamespace(id=9))
    get_user = AsyncMock(return_value={"id": 9})
    monkeypatch.setattr(users_routes.admin_user_svc, "create_local_user", create)
    monkeypatch.setattr(users_routes.admin_user_svc, "get_user", get_user)
    resp = await users_routes.create_admin_user(
        AdminUserCreateReq(username="bob", password=PASSWORD, role_codes=["viewer"]),
        session=AsyncMock(),
        principal=_principal(),
    )
    assert resp == {"id": 9}
    kwargs = create.await_args.kwargs
    assert kwargs["username"] == "bob" and kwargs["is_super"] is False
    assert kwargs["role_codes"] == ["viewer"] and kwargs["operator"] == "ops"


async def test_reset_super_password_requires_super(monkeypatch):
    reset = AsyncMock()
    monkeypatch.setattr(users_routes.admin_user_svc, "reset_password", reset)
    session = AsyncMock()
    session.get.return_value = SimpleNamespace(id=2, is_super=1)
    with pytest.raises(PermissionDenied):
        await users_routes.reset_admin_user_password(
            2, AdminUserResetPasswordReq(password=PASSWORD), session=session,
            principal=_principal(),
        )
    reset.assert_not_awaited()
    await users_routes.reset_admin_user_password(
        2, AdminUserResetPasswordReq(password=PASSWORD), session=session,
        principal=_principal(is_super=True),
    )
    reset.assert_awaited_once()


async def test_patch_grant_super_requires_super(monkeypatch):
    patch = AsyncMock(return_value={"id": 2})
    monkeypatch.setattr(users_routes.admin_user_svc, "patch_user", patch)
    session = AsyncMock()
    session.get.return_value = SimpleNamespace(id=2, is_super=0)
    with pytest.raises(PermissionDenied):
        await users_routes.patch_admin_user(
            2, AdminUserPatchReq(is_super=True), session=session, principal=_principal()
        )
    # 未变更 is_super（前端原样回传）不触发超管校验
    session.get.return_value = SimpleNamespace(id=2, is_super=1)
    await users_routes.patch_admin_user(
        2, AdminUserPatchReq(is_super=True, display_name="x"), session=session,
        principal=_principal(),
    )
    patch.assert_awaited_once()


async def test_create_local_user_validates_input():
    with pytest.raises(VangoghError) as ei:
        await admin_user_svc.create_local_user(
            AsyncMock(), username="a b", password=PASSWORD, display_name=None, operator="t"
        )
    assert ei.value.code == "ADMIN_USERNAME_INVALID"
    with pytest.raises(VangoghError) as ei:
        await admin_user_svc.create_local_user(
            AsyncMock(), username="bob", password="short", display_name=None, operator="t"
        )
    assert ei.value.code == "ADMIN_PASSWORD_WEAK"


async def test_create_local_user_hashes_password_and_maps_conflict():
    session = AsyncMock()
    session.add = MagicMock()
    user = await admin_user_svc.create_local_user(
        session, username="bob", password=PASSWORD, display_name=None, operator="t"
    )
    assert user.username == "bob" and user.display_name == "bob"
    assert verify_password(PASSWORD, user.password_hash)
    assert user.password_hash != PASSWORD

    session.flush.side_effect = IntegrityError("dup", {}, Exception())
    with pytest.raises(VangoghError) as ei:
        await admin_user_svc.create_local_user(
            session, username="bob", password=PASSWORD, display_name=None, operator="t"
        )
    assert (ei.value.code, ei.value.http_status) == ("ADMIN_USERNAME_EXISTS", 409)


async def test_reset_password_rehashes_and_revokes_sessions(monkeypatch):
    revoke = AsyncMock(return_value=2)
    monkeypatch.setattr(admin_user_svc.admin_tokens_svc, "revoke_user_sessions", revoke)
    user = SimpleNamespace(id=3, username="bob", password_hash=None)
    session = AsyncMock()
    session.get.return_value = user
    out = await admin_user_svc.reset_password(session, user_id=3, password=PASSWORD)
    assert out == {"id": 3, "revoked_sessions": 2}
    assert verify_password(PASSWORD, user.password_hash)
    revoke.assert_awaited_once_with(session, 3)


# ---------------- create-superuser CLI ----------------
class _FakeFactory:
    def __init__(self, existing):
        self.session = _session_returning(existing)
        self.session.add = MagicMock()

    def __call__(self):
        return self

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *exc):
        return False


@pytest.fixture
def fake_db(monkeypatch):
    import vangogh.common.db as db

    holder: dict = {}

    def install(existing):
        holder["factory"] = _FakeFactory(existing)
        monkeypatch.setattr(db, "get_session_factory", lambda: holder["factory"])
        engine = MagicMock()
        engine.dispose = AsyncMock()
        monkeypatch.setattr(db, "get_engine", lambda: engine)
        return holder["factory"].session

    return install


async def test_create_superuser_creates_super_account(fake_db):
    session = fake_db(None)
    msg = await cli.create_superuser("admin", PASSWORD, None, update_existing=False)
    assert "已创建" in msg
    created = session.add.call_args_list[0].args[0]
    assert created.username == "admin" and created.is_super == 1
    assert verify_password(PASSWORD, created.password_hash)


async def test_create_superuser_existing_requires_flag(fake_db):
    existing = SimpleNamespace(username="admin", password_hash=None, is_super=0, status="disabled")
    fake_db(existing)
    with pytest.raises(SystemExit):
        await cli.create_superuser("admin", PASSWORD, None, update_existing=False)
    msg = await cli.create_superuser("admin", PASSWORD, None, update_existing=True)
    assert "已更新" in msg
    assert existing.is_super == 1 and existing.status == "active"
    assert verify_password(PASSWORD, existing.password_hash)


async def test_create_superuser_rejects_weak_password(fake_db):
    fake_db(None)
    with pytest.raises(SystemExit):
        await cli.create_superuser("admin", "short", None, update_existing=False)


def test_cli_password_sources(monkeypatch):
    assert cli._read_password("from-arg-123") == "from-arg-123"
    monkeypatch.setenv("VANGOGH_ADMIN_PASSWORD", "from-env-123")
    assert cli._read_password(None) == "from-env-123"
    monkeypatch.delenv("VANGOGH_ADMIN_PASSWORD")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    with pytest.raises(SystemExit):
        cli._read_password(None)


def test_cli_without_args_starts_server(monkeypatch):
    called = []
    monkeypatch.setattr(cli, "_serve", lambda: called.append(True))
    cli.main([])
    assert called == [True]
