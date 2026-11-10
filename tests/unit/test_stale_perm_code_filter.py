"""已下线权限码的残留行在读路径被过滤。

权限码注册表下线某个 code 后（如 2026-06 撤掉的 content_changes.read），
admin_role_permissions 里可能残留旧行。读路径必须按 PERMISSION_CODES 过滤，
否则角色编辑页会把旧码整包回传、保存时被 validate_codes 以 400 拒掉。
这里测的是库中残留已下线权限码时的读取侧防御。
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from vangogh.admin.services import admin_role_svc, admin_user_svc


def _scalars_all(values):
    r = MagicMock()
    r.scalars.return_value.all.return_value = values
    return r


def _scalar_one(value):
    r = MagicMock()
    r.scalar_one.return_value = value
    return r


def _all(values):
    r = MagicMock()
    r.all.return_value = values
    return r


async def test_get_role_filters_stale_codes():
    role = SimpleNamespace(
        id=3,
        code="editor",
        name="编辑",
        description=None,
        created_at=None,
        updated_at=None,
        created_by=None,
    )
    session = AsyncMock()
    session.get = AsyncMock(return_value=role)
    session.execute = AsyncMock(
        side_effect=[
            _scalars_all(["content_changes.read", "tokens.read"]),  # 含已下线码
            _scalar_one(0),  # user_count
        ]
    )

    result = await admin_role_svc.get_role(session, 3)

    assert result["permission_codes"] == ["tokens.read"]


async def test_user_perm_codes_filter_stale_codes():
    user = SimpleNamespace(id=7, is_super=0)
    session = AsyncMock()
    session.execute = AsyncMock(
        return_value=_all(
            [
                ("editor", "content_changes.read"),
                ("editor", "audit.read"),
            ]
        )
    )

    role_codes, perm_codes = await admin_user_svc._load_user_roles_and_perms(session, user)

    assert role_codes == ["editor"]
    assert perm_codes == ["audit.read"]
