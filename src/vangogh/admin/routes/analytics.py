"""运营分析只读路由，按**视角**组织。

旧版是五个端点共用一个 ``source`` 参数。那套结构的问题不在实现，在于它把三种
不同的业务对象（分析师 / 对外应用 / 运营账号）塞进了同一套 Tab，于是笛卡尔积
里大半格子无意义，而界面无从表达"这个组合本来就不成立"。

现在一个视角一组端点，各自的筛选契约由 :mod:`_analytics_scope` 的依赖工厂给死，
越界参数直接 400。``source`` 不再是参数——它升格成了视角本身。

后台运营动作不在这里：它没有"用量"语义，归审计中心的 ``/audit/summary``。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, require_perm
from vangogh.admin.routes._analytics_scope import (
    client_scope,
    data_app_scope,
    flywheel_scope,
)
from vangogh.admin.services.analytics import (
    ClientScope,
    DataAppScope,
    FlywheelScope,
    client_lens,
    consumption,
    data_app_lens,
    flywheel,
    notes,
    ops_lens,
)
from vangogh.common.db import get_session

router = APIRouter(prefix="/analytics", tags=["analytics"])

_READ = Depends(require_perm("analytics.read"))
# 数据应用视角只认 data_apps.read：谁管应用谁看应用用量。同一份聚合还要
# 内嵌到应用详情页，若再叠一道 analytics.read，只管对接的运营打开详情页就会
# 看到一块「需运营分析权限」的空白——那是权限模型的问题，不该由页面来背。
_APPS_READ = Depends(require_perm("data_apps.read"))
_SESSION = Depends(get_session)
_CLIENT = Depends(client_scope)
_DATA_APP = Depends(data_app_scope)
_FLYWHEEL = Depends(flywheel_scope)


@router.get("/pulse")
async def pulse(
    hours: int = Query(default=24, ge=1, le=168, description="回看小时数"),
    session: AsyncSession = _SESSION,
    _p: AdminPrincipal = _READ,
):
    """全链路调用总量，给工作台的容量参考卡用。无筛选、固定窗口。

    唯一一个跨来源合计的口径，且只合计「调用次数」——那个词跨来源同义。想按人
    或按应用归因，请进对应的视角，那里的实体才是明确的。
    """
    return await ops_lens.pulse(session, hours=hours)


# ---------------------------------------------------------------- 分析师客户端


@router.get("/client/overview")
async def client_overview(
    scope: ClientScope = _CLIENT,
    session: AsyncSession = _SESSION,
    _p: AdminPrincipal = _READ,
):
    data = await client_lens.overview(session, scope)
    return _with_meta(data, notes.client_notes())


@router.get("/client/tools")
async def client_tools(
    scope: ClientScope = _CLIENT,
    session: AsyncSession = _SESSION,
    _p: AdminPrincipal = _READ,
):
    data = await client_lens.tools_stats(session, scope)
    return _with_meta(data, notes.client_notes())


@router.get("/client/role-packs")
async def client_role_packs(
    scope: ClientScope = _CLIENT,
    session: AsyncSession = _SESSION,
    _p: AdminPrincipal = _READ,
):
    """角色包用量。现在真的吃 role_code——旧版在这里硬传 None。"""
    data = await client_lens.roles_stats(session, scope)
    return _with_meta(data, notes.client_notes())


@router.get("/client/analysts")
async def client_analysts(
    scope: ClientScope = _CLIENT,
    session: AsyncSession = _SESSION,
    _p: AdminPrincipal = _READ,
):
    """分析师活跃度。旧版叫 /users 且不接 source，切来源数字一动不动。"""
    data = await client_lens.users_stats(session, scope)
    return _with_meta(data, notes.client_notes())


@router.get("/client/content")
async def client_content(
    scope: ClientScope = _CLIENT,
    session: AsyncSession = _SESSION,
    _p: AdminPrincipal = _READ,
):
    data = await consumption.content(session, scope)
    return _with_meta(data, notes.client_notes())


# ---------------------------------------------------------------- 对外数据应用


@router.get("/data-apps/overview")
async def data_app_overview(
    scope: DataAppScope = _DATA_APP,
    session: AsyncSession = _SESSION,
    _p: AdminPrincipal = _APPS_READ,
):
    data = await data_app_lens.overview(session, scope)
    return _with_meta(data, notes.data_app_notes())


@router.get("/data-apps/endpoints")
async def data_app_endpoints(
    scope: DataAppScope = _DATA_APP,
    session: AsyncSession = _SESSION,
    _p: AdminPrincipal = _APPS_READ,
):
    data = await data_app_lens.endpoints(session, scope)
    return _with_meta(data, notes.data_app_notes())


@router.get("/data-apps/content")
async def data_app_content(
    scope: DataAppScope = _DATA_APP,
    session: AsyncSession = _SESSION,
    _p: AdminPrincipal = _APPS_READ,
):
    """对外应用打了哪些表、跑了哪些模板、撞了哪些错。"""
    data = await consumption.content(session, scope)
    return _with_meta(data, notes.data_app_notes())


# ---------------------------------------------------------------- 内容与飞轮


@router.get("/flywheel")
async def flywheel_stats(
    scope: FlywheelScope = _FLYWHEEL,
    session: AsyncSession = _SESSION,
    _p: AdminPrincipal = _READ,
):
    """反馈 → 素材 → 提案 → 合入。只吃时间窗，不读审计表。"""
    funnel = await flywheel.feedback_funnel(session, scope)
    return _with_meta(
        {
            "funnel": funnel,
            "window": {"from": scope.start.isoformat(), "to": scope.end.isoformat()},
            "has_data": {
                "funnel": any(s["count"] for s in funnel.get("stages", []))
            },
        },
        notes.flywheel_notes(),
    )


# ---------------------------------------------------------------- meta 装配


def _with_meta(data: dict[str, Any], notes_: list[notes.Note]) -> dict[str, Any]:
    """把 ``has_data`` 从顶层挪进 ``meta``，避免同一份数据下发两遍。

    前端所有判空都读 ``meta.has_data``；顶层那份曾经并存，结果是两种约定各占
    一半（analytics 读 meta 里的、audit 读顶层的），前端因此没法用一份实现收口。
    """
    has_data = data.pop("has_data", {})
    return {**data, "meta": notes.as_meta(notes=notes_, has_data=has_data)}
