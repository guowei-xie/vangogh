"""后台用户管理路由。

读写分离：list/get 走 admin_users.read；create/patch/reset-password/rebind-lark/enable/disable/PAT
走 admin_users.write。开通方式：本地账号在此手动建（POST /admin-users），飞书账号由首登自动建号
（见 admin_user_svc.upsert_by_lark）。

建超管账号 / 把账号设为超管 / 重置超管的密码需要操作者本身是超管——否则持 admin_users.write
的普通管理员可以借此提权（patch 设 is_super 同理，见 patch_admin_user）。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, require_perm
from vangogh.admin.schemas import (
    AdminUserCreateReq,
    AdminUserDetailResp,
    AdminUserListItem,
    AdminUserPatchReq,
    AdminUserRebindLarkReq,
    AdminUserResetPasswordReq,
    CreatePatReq,
    CreatePatResp,
    PatListItem,
    UpdatePatExpiresReq,
)
from vangogh.admin.services import admin_tokens_svc, admin_user_svc, plugin_build_svc
from vangogh.common.db import get_session
from vangogh.common.errors import PermissionDenied
from vangogh.common.models import AdminUser

router = APIRouter(prefix="/admin-users", tags=["admin-users"])


@router.get("", response_model=list[AdminUserListItem])
async def list_admin_users(
    archived: bool | None = Query(
        None,
        description=(
            "None=只看在用（status=active，默认）；True=只看已停用（disabled）。"
        ),
    ),
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = Depends(require_perm("admin_users.read")),
):
    return await admin_user_svc.list_users(session, archived=archived)


def _require_super(principal: AdminPrincipal) -> None:
    if not principal.is_super:
        raise PermissionDenied(required=["super"], have=sorted(principal.permission_codes))


@router.post("", response_model=AdminUserDetailResp, status_code=201)
async def create_admin_user(
    req: AdminUserCreateReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = Depends(require_perm("admin_users.write")),
):
    """手动建本地账号（用户名 + 初始密码）。建超管账号需操作者本身为超管。"""
    if req.is_super:
        _require_super(principal)
    user = await admin_user_svc.create_local_user(
        session,
        username=req.username,
        password=req.password,
        display_name=req.display_name,
        is_super=req.is_super,
        role_codes=req.role_codes,
        operator=principal.username,
    )
    return await admin_user_svc.get_user(session, user.id)


@router.post("/{user_id}/reset-password")
async def reset_admin_user_password(
    user_id: int,
    req: AdminUserResetPasswordReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = Depends(require_perm("admin_users.write")),
):
    """设置 / 重置本地登录密码，并撤销该账号全部登录会话。重置超管密码需操作者本身为超管。"""
    target = await session.get(AdminUser, user_id)
    if target is not None and target.is_super:
        _require_super(principal)
    return await admin_user_svc.reset_password(session, user_id=user_id, password=req.password)


@router.get("/{user_id}", response_model=AdminUserDetailResp)
async def get_admin_user(
    user_id: int,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = Depends(require_perm("admin_users.read")),
):
    return await admin_user_svc.get_user(session, user_id)


@router.patch("/{user_id}", response_model=AdminUserDetailResp)
async def patch_admin_user(
    user_id: int,
    req: AdminUserPatchReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = Depends(require_perm("admin_users.write")),
):
    # 授予 / 收回超管需操作者本身为超管，否则 admin_users.write 可借此提权。
    # 只在真正变更时校验：前端编辑表单会原样回传当前 is_super。
    if req.is_super is not None:
        target = await session.get(AdminUser, user_id)
        if target is not None and bool(target.is_super) != req.is_super:
            _require_super(principal)
    return await admin_user_svc.patch_user(
        session,
        user_id=user_id,
        display_name=req.display_name,
        is_super=req.is_super,
        status=req.status,
        role_codes=req.role_codes,
        operator_user_id=principal.user_id,
        operator=principal.username,
    )


@router.post("/{user_id}/rebind-lark", response_model=AdminUserDetailResp)
async def rebind_admin_user_lark(
    user_id: int,
    req: AdminUserRebindLarkReq,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = Depends(require_perm("admin_users.write")),
):
    """重绑 / 解绑飞书身份。两者都留空即解绑，之后该账号无法飞书登录。"""
    await admin_user_svc.rebind_lark(
        session, user_id, lark_open_id=req.lark_open_id, lark_email=req.lark_email
    )
    return await admin_user_svc.get_user(session, user_id)


@router.post("/{user_id}/disable")
async def disable_admin_user(
    user_id: int,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = Depends(require_perm("admin_users.write")),
):
    return await admin_user_svc.set_status(
        session, user_id=user_id, status="disabled", operator_user_id=principal.user_id
    )


@router.post("/{user_id}/enable")
async def enable_admin_user(
    user_id: int,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = Depends(require_perm("admin_users.write")),
):
    return await admin_user_svc.set_status(
        session, user_id=user_id, status="active", operator_user_id=principal.user_id
    )


# —— 个人访问令牌（PAT）：作为后台用户的子资源，供该账号在运营技能里 Bearer 调用 —— #
@router.get("/{user_id}/tokens", response_model=list[PatListItem])
async def list_user_tokens(
    user_id: int,
    archived: bool | None = Query(
        None, description="None=只看在用（默认）；True=只看已停用（revoked/expired）。"
    ),
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = Depends(require_perm("admin_users.read")),
):
    return await admin_tokens_svc.list_pats(session, admin_user_id=user_id, archived=archived)


@router.post("/{user_id}/tokens", response_model=CreatePatResp)
async def create_user_token(
    user_id: int,
    req: CreatePatReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = Depends(require_perm("admin_users.write")),
):
    """为该后台账号签发 PAT，明文仅返回一次（附运营 skill 安装说明直链）。"""
    resp = await admin_tokens_svc.create_pat(
        session,
        admin_user_id=user_id,
        label=req.label,
        expires_in_days=req.expires_in_days,
        operator=principal.username,
    )
    return {
        **resp,
        "install_channels": [
            c.model_dump() for c in plugin_build_svc.install_channels_for_pat()
        ],
    }


@router.post("/{user_id}/tokens/{token_id}/revoke")
async def revoke_user_token(
    user_id: int,
    token_id: int,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = Depends(require_perm("admin_users.write")),
):
    result = await admin_tokens_svc.revoke_pat(session, token_id, admin_user_id=user_id)
    return {"ok": True, **result}


@router.patch("/{user_id}/tokens/{token_id}/expires")
async def update_user_token_expires(
    user_id: int,
    token_id: int,
    req: UpdatePatExpiresReq,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = Depends(require_perm("admin_users.write")),
):
    result = await admin_tokens_svc.update_pat_expires(
        session, token_id, req.expires_at, admin_user_id=user_id
    )
    return {"ok": True, **result}
