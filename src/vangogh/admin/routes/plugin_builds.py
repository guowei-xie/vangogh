"""插件 / Skill 包产物查询路由（只读）：列出各渠道当前产物与下载 / 安装说明直链。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from vangogh.admin.auth import AdminPrincipal, require_perm
from vangogh.admin.services import plugin_build_svc

router = APIRouter(prefix="/plugin-builds", tags=["plugin-builds"])

# 模块级 Depends 单例：与其余 14 个路由文件一致，也是 ruff B008 要求的形式。
_PB_READ = Depends(require_perm("plugin_builds.read"))


@router.get("/channels")
async def list_channels(_p: AdminPrincipal = _PB_READ) -> list[dict]:
    return [c.model_dump() for c in plugin_build_svc.list_channels()]
