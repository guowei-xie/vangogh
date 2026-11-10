"""当前登录 principal 信息。前端登录后调用以获取菜单/按钮权限。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, get_principal
from vangogh.admin.schemas import AdminSessionResp, BoundRolePackInfo
from vangogh.admin.services import role_pack_operator_svc
from vangogh.common.db import get_session

router = APIRouter(tags=["session"])


@router.get("/session", response_model=AdminSessionResp)
async def get_session_info(
    principal: AdminPrincipal = Depends(get_principal),
    session: AsyncSession = Depends(get_session),
):
    bound: BoundRolePackInfo | None = None
    # 角色运营绑定只影响非超管的数据域；前端据此展示「仅本角色」提示条。
    if principal.scoped_role_pack_id is not None and principal.user_id is not None:
        binding = await role_pack_operator_svc.get_binding_by_user_ids(
            session, [principal.user_id]
        )
        if (info := binding.get(principal.user_id)) is not None:
            bound = BoundRolePackInfo(**info)
    return AdminSessionResp(
        username=principal.username,
        display_name=principal.display_name,
        is_super=principal.is_super,
        source=principal.source,
        user_id=principal.user_id,
        permissions=sorted(principal.permission_codes),
        bound_role_pack=bound,
    )
