"""权限注册表只读接口；任意已登录 principal 都可拉，供权限选择器渲染。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from vangogh.admin.auth import AdminPrincipal, get_principal
from vangogh.common.permissions import PERMISSION_CODES, grouped_for_picker

router = APIRouter(prefix="/permissions", tags=["permissions"])


@router.get("")
async def list_permissions(
    _p: AdminPrincipal = Depends(get_principal),
):
    return {
        "groups": grouped_for_picker(),
        "codes": sorted(PERMISSION_CODES),
    }
