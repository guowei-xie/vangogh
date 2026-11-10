"""角色包 ↔ 后台运营 1:1 绑定服务：bind/unbind/ensure_builtin_role。

风格对齐 test_feedback_materials.py：AsyncMock session + side_effect 序列模拟查库。
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from vangogh.admin.services import role_pack_operator_svc as svc
from vangogh.common.errors import VangoghError
from vangogh.common.models import AdminRolePermission, AdminUserRole, RolePackOperator
from vangogh.common.permissions import (
    BUILTIN_OPERATOR_ROLE_CODE,
    BUILTIN_OPERATOR_ROLE_PERMS,
    PERMISSION_CODES,
)


def _scalar(value):
    r = MagicMock()
    r.scalar_one_or_none.return_value = value
    return r


def _first(value):
    r = MagicMock()
    r.first.return_value = value
    return r


def _scalars_all(values):
    r = MagicMock()
    r.scalars.return_value.all.return_value = values
    return r


def _rp(rp_id: int = 1, code: str = "ecom_ops"):
    return SimpleNamespace(id=rp_id, code=code, name="运营分析师")


def _user(user_id: int = 3, *, status: str = "active", is_super: int = 0, username: str = "zhang.san"):
    return SimpleNamespace(id=user_id, username=username, display_name=username, status=status, is_super=is_super)


def _builtin_role(role_id: int = 9):
    return SimpleNamespace(id=role_id, code=BUILTIN_OPERATOR_ROLE_CODE)


@pytest.fixture
def invalidated(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(svc, "invalidate_principal_cache", calls.append)
    return calls


def test_builtin_perms_are_registered_codes():
    assert BUILTIN_OPERATOR_ROLE_PERMS <= PERMISSION_CODES


# ---------------- bind ----------------
async def test_bind_success_attaches_builtin_role_and_audits(invalidated):
    session = AsyncMock()
    session.add = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            _scalar(_rp()),                                    # role pack
            _first(None),                                      # 已绑其它角色包？无
            _first(None),                                      # 本角色包现有绑定？无
            _scalar(_builtin_role()),                          # ensure: 内置角色已存在
            _scalars_all(sorted(BUILTIN_OPERATOR_ROLE_PERMS)), # ensure: 权限码已对齐
            _scalar(None),                                     # 用户尚未挂内置角色
        ]
    )
    session.get = AsyncMock(return_value=_user())

    result = await svc.bind_operator(session, "ecom_ops", 3, operator="admin")

    assert result == {
        "ok": True,
        "role_pack_id": 1,
        "admin_user_id": 3,
        "previous_admin_user_id": None,
    }
    added = [c.args[0] for c in session.add.call_args_list]
    assert any(isinstance(a, RolePackOperator) and a.granted_by == "admin" for a in added)
    assert any(
        isinstance(a, AdminUserRole) and a.granted_by == "system:rp_binding" for a in added
    )
    audit = next(a for a in added if getattr(a, "tool", None) == "role_pack.operator_bind")
    assert audit.details["admin_user_id"] == 3
    session.commit.assert_awaited_once()
    assert invalidated == ["zhang.san"]


async def test_bind_replaces_previous_operator_and_invalidates_both(invalidated):
    prev_binding = SimpleNamespace(role_pack_id=1, admin_user_id=2)
    prev_user = _user(2, username="old.ops")
    session = AsyncMock()
    session.add = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            _scalar(_rp()),                                    # role pack
            _first(None),                                      # 新人未绑其它角色包
            _first((prev_binding, prev_user)),                 # 本角色包已有旧绑定
            _scalar(9),                                        # detach: 内置角色 id
            MagicMock(),                                       # detach: delete 执行
            _scalar(_builtin_role()),                          # ensure: 内置角色已存在
            _scalars_all(sorted(BUILTIN_OPERATOR_ROLE_PERMS)),
            _scalar(None),                                     # 新人未挂内置角色
        ]
    )
    session.get = AsyncMock(return_value=_user())

    result = await svc.bind_operator(session, "ecom_ops", 3, operator="admin")

    assert result["previous_admin_user_id"] == 2
    session.delete.assert_awaited_once_with(prev_binding)
    assert set(invalidated) == {"zhang.san", "old.ops"}


async def test_bind_same_user_is_noop():
    binding = SimpleNamespace(role_pack_id=1, admin_user_id=3)
    session = AsyncMock()
    session.add = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            _scalar(_rp()),
            _first(None),
            _first((binding, _user())),  # 已绑定同一人
        ]
    )
    session.get = AsyncMock(return_value=_user())

    result = await svc.bind_operator(session, "ecom_ops", 3, operator="admin")

    assert result["ok"] is True
    assert result["previous_admin_user_id"] is None
    session.add.assert_not_called()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    "user, expected_code",
    [
        (None, "ADMIN_USER_NOT_FOUND"),
        (_user(status="disabled"), "OPERATOR_USER_DISABLED"),
        (_user(is_super=1), "OPERATOR_IS_SUPER"),
    ],
)
async def test_bind_rejects_invalid_user(user, expected_code):
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[_scalar(_rp())])
    session.get = AsyncMock(return_value=user)

    with pytest.raises(VangoghError) as ei:
        await svc.bind_operator(session, "ecom_ops", 3, operator="admin")
    assert ei.value.code == expected_code


async def test_bind_rejects_user_already_bound_elsewhere():
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            _scalar(_rp()),
            _first((99, "other_pack")),  # 已绑其它角色包
        ]
    )
    session.get = AsyncMock(return_value=_user())

    with pytest.raises(VangoghError) as ei:
        await svc.bind_operator(session, "ecom_ops", 3, operator="admin")
    assert ei.value.code == "OPERATOR_ALREADY_BOUND"
    assert ei.value.details == {"bound_role_pack_code": "other_pack"}


async def test_bind_role_pack_not_found():
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[_scalar(None)])
    with pytest.raises(VangoghError) as ei:
        await svc.bind_operator(session, "nope", 3, operator="admin")
    assert ei.value.code == "ROLE_PACK_NOT_FOUND"


# ---------------- unbind ----------------
async def test_unbind_removes_binding_and_builtin_role(invalidated):
    binding = SimpleNamespace(role_pack_id=1, admin_user_id=3)
    session = AsyncMock()
    session.add = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            _scalar(_rp()),
            _first((binding, _user())),
            _scalar(9),      # detach: 内置角色 id
            MagicMock(),     # detach: delete 执行
        ]
    )

    result = await svc.unbind_operator(session, "ecom_ops", operator="admin")

    assert result == {"ok": True, "removed": True}
    session.delete.assert_awaited_once_with(binding)
    audit = session.add.call_args.args[0]
    assert audit.tool == "role_pack.operator_unbind"
    assert invalidated == ["zhang.san"]


async def test_unbind_is_idempotent_when_no_binding(invalidated):
    session = AsyncMock()
    session.add = MagicMock()
    session.execute = AsyncMock(side_effect=[_scalar(_rp()), _first(None)])

    result = await svc.unbind_operator(session, "ecom_ops", operator="admin")

    assert result == {"ok": True, "removed": False}
    session.delete.assert_not_awaited()
    session.commit.assert_not_awaited()
    assert invalidated == []


# ---------------- ensure_builtin_role ----------------
async def test_ensure_builtin_role_creates_when_missing():
    session = AsyncMock()
    session.add = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            _scalar(None),      # 角色不存在
            _scalars_all([]),   # 新角色无权限码
        ]
    )

    async def _flush():
        session.add.call_args_list[0].args[0].id = 9

    session.flush = AsyncMock(side_effect=_flush)

    role = await svc.ensure_builtin_role(session)

    assert role.code == BUILTIN_OPERATOR_ROLE_CODE
    perms_added = {
        a.args[0].permission_code
        for a in session.add.call_args_list
        if isinstance(a.args[0], AdminRolePermission)
    }
    assert perms_added == set(BUILTIN_OPERATOR_ROLE_PERMS)


async def test_ensure_builtin_role_realigns_drifted_perms():
    """存在但权限码漂移（多了 tokens.write、少了三个）→ 多删少补对齐常量。"""
    session = AsyncMock()
    session.add = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            _scalar(_builtin_role()),
            _scalars_all(["feedback.read", "tokens.write"]),
            MagicMock(),  # delete 漂移权限码
        ]
    )

    await svc.ensure_builtin_role(session)

    perms_added = {
        a.args[0].permission_code
        for a in session.add.call_args_list
        if isinstance(a.args[0], AdminRolePermission)
    }
    assert perms_added == set(BUILTIN_OPERATOR_ROLE_PERMS) - {"feedback.read"}
    # 共执行 3 次：查角色、查现有权限码、删除漂移码。
    assert session.execute.await_count == 3
