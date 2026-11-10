"""内置「角色运营」后台角色的守护逻辑。

- admin_role_svc：patch/delete 对内置 code 拒绝（409 ADMIN_ROLE_BUILTIN）。
- admin_user_svc.patch_user：账号存在角色包绑定时，全量替换 role_codes 会强制并入内置角色，
  防止「绑定在、权限没了」的悬空态。
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from vangogh.admin.services import admin_role_svc, admin_user_svc
from vangogh.common.errors import VangoghError
from vangogh.common.models import AdminUserRole
from vangogh.common.permissions import (
    BUILTIN_OPERATOR_ROLE_CODE,
    BUILTIN_OPERATOR_ROLE_PERMS,
)


def _scalar(value):
    r = MagicMock()
    r.scalar_one_or_none.return_value = value
    return r


def _all(values):
    r = MagicMock()
    r.all.return_value = values
    return r


def _scalars_all(values):
    r = MagicMock()
    r.scalars.return_value.all.return_value = values
    return r


def _builtin_role():
    return SimpleNamespace(id=9, code=BUILTIN_OPERATOR_ROLE_CODE, name="角色运营")


async def test_patch_role_rejects_builtin():
    session = AsyncMock()
    session.get = AsyncMock(return_value=_builtin_role())
    with pytest.raises(VangoghError) as ei:
        await admin_role_svc.patch_role(
            session, role_id=9, name="改名", description=None, permission_codes=None
        )
    assert ei.value.code == "ADMIN_ROLE_BUILTIN"
    assert ei.value.http_status == 409


async def test_delete_role_rejects_builtin():
    session = AsyncMock()
    session.get = AsyncMock(return_value=_builtin_role())
    with pytest.raises(VangoghError) as ei:
        await admin_role_svc.delete_role(session, role_id=9)
    assert ei.value.code == "ADMIN_ROLE_BUILTIN"


async def test_patch_user_force_merges_builtin_role_when_bound(monkeypatch):
    """有角色包绑定的账号：role_codes 全量替换时静默并入内置角色，绑定权限不悬空。"""
    monkeypatch.setattr(admin_user_svc, "invalidate_principal_cache", lambda *_: None)
    user = SimpleNamespace(
        id=7,
        username="ops",
        display_name="ops",
        is_super=0,
        status="active",
        lark_open_id=None,
        lark_email=None,
        last_login_at=None,
        created_at=None,
        updated_at=None,
        created_by=None,
    )
    session = AsyncMock()
    session.add = MagicMock()
    session.get = AsyncMock(return_value=user)
    session.execute = AsyncMock(
        side_effect=[
            _all([(5, "editor")]),                              # _resolve_role_ids
            _all([(7, 1, "ecom_ops", "运营分析师")]),               # 存在角色包绑定（批量反查）
            _scalar(_builtin_role()),                           # ensure: 内置角色已存在
            _scalars_all(sorted(BUILTIN_OPERATOR_ROLE_PERMS)),  # ensure: 权限码已对齐
            _scalars_all([9]),                                  # 现有角色：仅内置
            _all([("editor", "content_assets.read")]),          # get_user: roles+perms
            _all([(7, 1, "ecom_ops", "运营分析师")]),               # get_user: 绑定回填
        ]
    )

    result = await admin_user_svc.patch_user(
        session,
        user_id=7,
        display_name=None,
        is_super=None,
        status=None,
        role_codes=["editor"],  # 试图只留 editor，把内置角色摘掉
        operator_user_id=1,
        operator="admin",
    )

    # 内置角色（id=9）在 current 里且被并入 new_ids → 不产生删除；只新增 editor（id=5）。
    added = [c.args[0] for c in session.add.call_args_list if isinstance(c.args[0], AdminUserRole)]
    assert [a.role_id for a in added] == [5]
    assert result["bound_role_pack"] == {"id": 1, "code": "ecom_ops", "name": "运营分析师"}
