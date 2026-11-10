"""后台角色 + 权限码绑定服务。"""
from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import invalidate_principal_cache
from vangogh.common.errors import VangoghError
from vangogh.common.models import AdminRole, AdminRolePermission, AdminUserRole
from vangogh.common.permissions import (
    BUILTIN_OPERATOR_ROLE_CODE,
    PERMISSION_CODES,
    validate_codes,
)


def _assert_not_builtin(role: AdminRole) -> None:
    """内置「角色运营」角色由系统维护（权限码以代码常量为准），禁止后台手动改/删。"""
    if role.code == BUILTIN_OPERATOR_ROLE_CODE:
        raise VangoghError("ADMIN_ROLE_BUILTIN", "内置角色由系统维护，不可修改/删除", 409)


async def _user_count(session: AsyncSession, role_id: int) -> int:
    return int(
        (
            await session.execute(
                select(func.count())
                .select_from(AdminUserRole)
                .where(AdminUserRole.role_id == role_id)
            )
        ).scalar_one()
    )


async def _perm_codes_of_role(session: AsyncSession, role_id: int) -> list[str]:
    rows = (
        await session.execute(
            select(AdminRolePermission.permission_code).where(
                AdminRolePermission.role_id == role_id
            )
        )
    ).scalars().all()
    # 权限码下线后库里可能残留旧行（迁移前的窗口期），这里按注册表过滤，
    # 避免旧码进入编辑表单、保存时整包回传被 validate_codes 拒掉。
    # patch_role 的 diff 读的是未过滤的原始行，因此任何一次保存都会顺带删掉残留码。
    return sorted(c for c in rows if c in PERMISSION_CODES)


async def list_roles(session: AsyncSession) -> list[dict]:
    roles = (
        await session.execute(select(AdminRole).order_by(AdminRole.id))
    ).scalars().all()
    if not roles:
        return []
    ids = [r.id for r in roles]
    # 一次性聚合 user_count 与 permission_count
    uc_rows = (
        await session.execute(
            select(AdminUserRole.role_id, func.count())
            .where(AdminUserRole.role_id.in_(ids))
            .group_by(AdminUserRole.role_id)
        )
    ).all()
    user_counts = {rid: int(c) for rid, c in uc_rows}
    pc_rows = (
        await session.execute(
            select(AdminRolePermission.role_id, func.count())
            .where(AdminRolePermission.role_id.in_(ids))
            .group_by(AdminRolePermission.role_id)
        )
    ).all()
    perm_counts = {rid: int(c) for rid, c in pc_rows}
    return [
        {
            "id": r.id,
            "code": r.code,
            "name": r.name,
            "description": r.description,
            "builtin": r.code == BUILTIN_OPERATOR_ROLE_CODE,
            "user_count": user_counts.get(r.id, 0),
            "permission_count": perm_counts.get(r.id, 0),
        }
        for r in roles
    ]


async def get_role(session: AsyncSession, role_id: int) -> dict:
    role = await session.get(AdminRole, role_id)
    if role is None:
        raise VangoghError("ADMIN_ROLE_NOT_FOUND", "后台角色不存在", 404)
    return {
        "id": role.id,
        "code": role.code,
        "name": role.name,
        "description": role.description,
        "builtin": role.code == BUILTIN_OPERATOR_ROLE_CODE,
        "permission_codes": await _perm_codes_of_role(session, role.id),
        "user_count": await _user_count(session, role.id),
        "created_at": role.created_at,
        "updated_at": role.updated_at,
        "created_by": role.created_by,
    }


async def create_role(
    session: AsyncSession,
    *,
    code: str,
    name: str,
    description: str | None,
    permission_codes: list[str],
    operator: str,
) -> dict:
    validate_codes(permission_codes)

    role = AdminRole(code=code, name=name, description=description, created_by=operator)
    session.add(role)
    try:
        # 依赖 uq_admin_roles_code：并发同 code 创建里，输者在 commit 抛 IntegrityError。
        await session.flush()
        for pc in dict.fromkeys(permission_codes):
            session.add(AdminRolePermission(role_id=role.id, permission_code=pc))
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise VangoghError("ADMIN_ROLE_EXISTS", f"角色 {code} 已存在", 409) from None
    # MySQL server_default 不会自动回填到 Python 对象（aiomysql 不支持 RETURNING）；
    # session_factory 又开了 expire_on_commit=False，所以必须显式 refresh 才能拿到 created_at/updated_at。
    await session.refresh(role)
    return await get_role(session, role.id)


async def patch_role(
    session: AsyncSession,
    *,
    role_id: int,
    name: str | None,
    description: str | None,
    permission_codes: list[str] | None,
) -> dict:
    role = await session.get(AdminRole, role_id)
    if role is None:
        raise VangoghError("ADMIN_ROLE_NOT_FOUND", "后台角色不存在", 404)
    _assert_not_builtin(role)

    if name is not None:
        role.name = name
    if description is not None:
        role.description = description

    if permission_codes is not None:
        validate_codes(permission_codes)
        current = set(
            (
                await session.execute(
                    select(AdminRolePermission.permission_code).where(
                        AdminRolePermission.role_id == role.id
                    )
                )
            ).scalars().all()
        )
        new_set = set(permission_codes)
        to_remove = current - new_set
        to_add = new_set - current
        if to_remove:
            await session.execute(
                delete(AdminRolePermission)
                .where(AdminRolePermission.role_id == role.id)
                .where(AdminRolePermission.permission_code.in_(to_remove))
            )
        for pc in to_add:
            session.add(AdminRolePermission(role_id=role.id, permission_code=pc))

    await session.commit()
    # onupdate=func.now() 是 DB 侧的，expire_on_commit=False 后 Python 端不刷新；显式 refresh。
    await session.refresh(role)
    # 角色权限变了，所有绑定该角色的用户的缓存都失效；用最粗粒度的全清。
    invalidate_principal_cache()
    return await get_role(session, role.id)


async def delete_role(session: AsyncSession, role_id: int) -> None:
    role = await session.get(AdminRole, role_id)
    if role is None:
        raise VangoghError("ADMIN_ROLE_NOT_FOUND", "后台角色不存在", 404)
    _assert_not_builtin(role)
    if (await _user_count(session, role.id)) > 0:
        raise VangoghError(
            "ADMIN_ROLE_IN_USE",
            "该角色仍有用户绑定，请先解绑后再删除",
            409,
        )
    # CASCADE 会清掉 role_permissions；user_roles 在前置守护下应为 0 行。
    await session.delete(role)
    await session.commit()
    invalidate_principal_cache()
