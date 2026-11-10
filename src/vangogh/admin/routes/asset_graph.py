"""资产全景图：一次返回整张关系图，筛选在前端本地做（数据量足够小）。

节点详情不另开接口：前端抽屉按节点 kind 复用各资产既有详情接口。
"""
from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, require_perm
from vangogh.admin.services import asset_graph_svc
from vangogh.common.config import get_config
from vangogh.common.db import get_session
from vangogh.common.errors import VangoghError
from vangogh.common.timebase import now_db

router = APIRouter(prefix="/asset-graph", tags=["asset-graph"])

# 不用 Literal[7, 30, 90]：query 参数是字符串，FastAPI 不会把 "30" 强转去匹配 int 字面量。
WINDOW_DAYS = (7, 30, 90)
_GRAPH_READ = Depends(require_perm("asset_graph.read"))


@router.get("")
async def get_asset_graph(
    window_days: int = Query(30, description="热度时间窗（天）：7 / 30 / 90"),
    include_draft: bool = Query(False, description="是否把每个角色包的最新草稿也画进来"),
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _GRAPH_READ,
):
    if window_days not in WINDOW_DAYS:
        raise VangoghError(
            "BAD_WINDOW", f"热度时间窗只支持 {WINDOW_DAYS} 天", 400,
            details={"accepts": list(WINDOW_DAYS)},
        )
    end = now_db()
    start = end - timedelta(days=window_days)
    graph = await asset_graph_svc.get_graph(
        session,
        window_start=start,
        window_end=end,
        include_draft=include_draft,
        scope_role_pack_id=principal.scoped_role_pack_id,
        data_source_codes={c: cfg.enabled for c, cfg in get_config().data_sources.items()},
    )
    graph["meta"].update(window_days=window_days, window_start=start, window_end=end)
    return graph
