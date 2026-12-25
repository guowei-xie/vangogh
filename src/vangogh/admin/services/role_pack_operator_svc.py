"""角色包 ↔ 后台运营 1:1 绑定服务。

被绑定的运营在后台仅可维护本角色包：审批反馈/素材、审核并 apply 提案、组装版本并发布
（数据域见 admin/auth.py 的 AdminPrincipal.scoped_role_pack_id，写与读的收敛规则见
admin/services/scope_svc.py）。绑定时自动挂载内置「角色运营」后台角色
（get-or-create + 权限码全量对齐常量集合），解绑时自动卸载——1:1 语义下解绑即
「无其他绑定」，可直接移除；用户手动另挂的其它后台角色不受影响。
"""
from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import invalidate_principal_cache
from vangogh.admin.services.role_pack_svc import require_role_pack
from vangogh.common.errors import VangoghError
from vangogh.common.models import (
    AdminRole,
    AdminRolePermission,
    AdminUser,
    AdminUserRole,
    RolePack,
    RolePackOperator,
)
from vangogh.common.permissions import (
    BUILTIN_OPERATOR_ROLE_CODE,
    BUILTIN_OPERATOR_ROLE_NAME,
    BUILTIN_OPERATOR_ROLE_PERMS,
)
from vangogh.gateway.audit import write_audit


async def ensure_builtin_role(session: AsyncSession) -> AdminRole:
    """get-or-create 内置「角色运营」后台角色，并把权限码全量对齐到常量集合（多删少补）。

    幂等：常量变更后，下一次绑定/patch_user 触发即自动对齐，无需迁移种子数据。
    """
    role = (
        await session.execute(
            select(AdminRole).where(AdminRole.code == BUILTIN_OPERATOR_ROLE_CODE)
        )
    ).scalar_one_or_none()
    if role is None:
        role = AdminRole(
            code=BUILTIN_OPERATOR_ROLE_CODE,
            name=BUILTIN_OPERATOR_ROLE_NAME,
            description=(
                "内置角色：由角色包绑定运营时自动挂载，仅限本角色包——反馈池/素材池审批、"
                "提案审核与 apply、组装版本并发布。"
            ),
            created_by="system",
        )
        session.add(role)
        await session.flush()
    current = set(
        (
            await session.execute(
                select(AdminRolePermission.permission_code).where(
                    AdminRolePermission.role_id == role.id
                )
            )
        ).scalars().all()
    )
    to_remove = current - BUILTIN_OPERATOR_ROLE_PERMS
    to_add = BUILTIN_OPERATOR_ROLE_PERMS - current
    if to_remove:
        await session.execute(
            delete(AdminRolePermission)
            .where(AdminRolePermission.role_id == role.id)
            .where(AdminRolePermission.permission_code.in_(to_remove))
        )
    for pc in sorted(to_add):
        session.add(AdminRolePermission(role_id=role.id, permission_code=pc))
    return role


async def _current_binding(
    session: AsyncSession, role_pack_id: int
) -> tuple[RolePackOperator, AdminUser] | None:
    """查该角色包当前的绑定行及绑定人；未绑定返回 None。"""
    return (
        await session.execute(
            select(RolePackOperator, AdminUser)
            .join(AdminUser, AdminUser.id == RolePackOperator.admin_user_id)
            .where(RolePackOperator.role_pack_id == role_pack_id)
        )
    ).first()


async def _detach_builtin_role(session: AsyncSession, user_id: int) -> None:
    """卸载某用户的内置「角色运营」后台角色（角色不存在则无事发生）。"""
    role_id = (
        await session.execute(
            select(AdminRole.id).where(AdminRole.code == BUILTIN_OPERATOR_ROLE_CODE)
        )
    ).scalar_one_or_none()
    if role_id is None:
        return
    await session.execute(
        delete(AdminUserRole)
        .where(AdminUserRole.user_id == user_id)
        .where(AdminUserRole.role_id == role_id)
    )


async def _add_bind_audit(
    session: AsyncSession, tool: str, rp: RolePack, actor: str, details: dict[str, object]
) -> None:
    await write_audit(
        session,
        token_hash=None,
        role_pack_id=rp.id,
        # 与 role_pack_id 同时填：分析层按 role_code 聚合，只填 id 会让绑定/解绑
        # 这类运营动作在角色维度上恒为空。code 进了列就不必再塞 details。
        role_code=rp.code,
        tool=tool,
        payload=f"{rp.id}:{details.get('admin_user_id')}",
        tables=None,
        ok=True,
        err_code=None,
        latency_ms=None,
        details={"actor": actor, **details},
        commit=False,
    )


async def get_operator(session: AsyncSession, role_pack_code: str) -> dict:
    rp = await require_role_pack(session, role_pack_code)
    row = await _current_binding(session, rp.id)
    if row is None:
        return {"bound": False}
    binding, user = row
    return {
        "bound": True,
        "admin_user_id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "user_status": user.status,
        "granted_by": binding.granted_by,
        "granted_at": binding.granted_at,
    }


async def bind_operator(
    session: AsyncSession, role_pack_code: str, admin_user_id: int, operator: str
) -> dict:
    """绑定/换绑（PUT 替换语义）：原绑定人自动解绑并卸载内置角色。"""
    rp = await require_role_pack(session, role_pack_code)
    user = await session.get(AdminUser, admin_user_id)
    if user is None:
        raise VangoghError("ADMIN_USER_NOT_FOUND", "后台用户不存在", 404)
    if user.status != "active":
        raise VangoghError("OPERATOR_USER_DISABLED", "该账号已停用，不可绑定为角色运营", 409)
    if user.is_super:
        raise VangoghError("OPERATOR_IS_SUPER", "超级管理员天然全量可见，无需绑定", 409)

    # 一人只绑一个角色包：已绑其它角色包时拒绝，提示先解绑（避免静默换绑造成意外失守）。
    other = (
        await session.execute(
            select(RolePackOperator.role_pack_id, RolePack.code)
            .join(RolePack, RolePack.id == RolePackOperator.role_pack_id)
            .where(RolePackOperator.admin_user_id == user.id)
            .where(RolePackOperator.role_pack_id != rp.id)
        )
    ).first()
    if other is not None:
        raise VangoghError(
            "OPERATOR_ALREADY_BOUND",
            f"该账号已绑定角色包 {other[1]}，请先解绑",
            409,
            details={"bound_role_pack_code": other[1]},
        )

    previous = await _current_binding(session, rp.id)
    previous_user: AdminUser | None = previous[1] if previous else None
    if previous_user is not None and previous_user.id == user.id:
        return {
            "ok": True,
            "role_pack_id": rp.id,
            "admin_user_id": user.id,
            "previous_admin_user_id": None,
        }
    if previous is not None:
        await session.delete(previous[0])
        await session.flush()
        await _detach_builtin_role(session, previous_user.id)

    session.add(
        RolePackOperator(role_pack_id=rp.id, admin_user_id=user.id, granted_by=operator)
    )
    builtin = await ensure_builtin_role(session)
    has_builtin = (
        await session.execute(
            select(AdminUserRole.user_id)
            .where(AdminUserRole.user_id == user.id)
            .where(AdminUserRole.role_id == builtin.id)
        )
    ).scalar_one_or_none()
    if has_builtin is None:
        session.add(
            AdminUserRole(
                user_id=user.id, role_id=builtin.id, granted_by="system:rp_binding"
            )
        )
    await _add_bind_audit(
        session,
        "role_pack.operator_bind",
        rp,
        operator,
        {
            "admin_user_id": user.id,
            "username": user.username,
            "previous_admin_user_id": previous_user.id if previous_user else None,
            "previous_username": previous_user.username if previous_user else None,
        },
    )
    await session.commit()
    invalidate_principal_cache(user.username)
    if previous_user is not None:
        invalidate_principal_cache(previous_user.username)
    return {
        "ok": True,
        "role_pack_id": rp.id,
        "admin_user_id": user.id,
        "previous_admin_user_id": previous_user.id if previous_user else None,
    }


async def unbind_operator(
    session: AsyncSession, role_pack_code: str, operator: str
) -> dict:
    """解绑（幂等）：删绑定行并卸载内置「角色运营」后台角色。"""
    rp = await require_role_pack(session, role_pack_code)
    row = await _current_binding(session, rp.id)
    if row is None:
        return {"ok": True, "removed": False}
    binding, user = row
    await session.delete(binding)
    await session.flush()
    await _detach_builtin_role(session, user.id)
    await _add_bind_audit(
        session,
        "role_pack.operator_unbind",
        rp,
        operator,
        {"admin_user_id": user.id, "username": user.username},
    )
    await session.commit()
    invalidate_principal_cache(user.username)
    return {"ok": True, "removed": True}


async def get_binding_by_user_ids(
    session: AsyncSession, user_ids: list[int]
) -> dict[int, dict]:
    """批量反查绑定：{admin_user_id: {"id","code","name"}}，供用户列表/详情回填。"""
    if not user_ids:
        return {}
    rows = (
        await session.execute(
            select(RolePackOperator.admin_user_id, RolePack.id, RolePack.code, RolePack.name)
            .join(RolePack, RolePack.id == RolePackOperator.role_pack_id)
            .where(RolePackOperator.admin_user_id.in_(user_ids))
        )
    ).all()
    return {uid: {"id": rid, "code": code, "name": name} for uid, rid, code, name in rows}
