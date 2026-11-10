"""视角路由的依赖工厂 + 越界筛选参数硬拒。

**这道守卫是整次重构的关键。** 旧 bug 能活几个月的根因不是谁粗心，而是
FastAPI 默认**静默忽略**未声明的 query 参数：前端给 ``/analytics/users`` 传
``source``、给 ``/analytics/roles`` 传 ``role_code``，后端签名里没有，于是参数
被丢掉、页面照常渲染、数字一动不动，没有任何一端会报错。

只要那个默认行为还在，"记得让前后端对齐"就永远是靠人自觉。现在把它变成结构：
每个视角声明 ``ACCEPTS``，收到不属于自己的筛选参数一律 400，附上它到底接受
什么。前端第一次联调就会看到红条，而不是上线几个月后由运营发现「货不对版」。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, TypeVar

from fastapi import Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.services.analytics import (
    ANALYTICS_FILTER_KEYS,
    ClientScope,
    DataAppScope,
    FlywheelScope,
    Granularity,
    OpsScope,
    parse_window,
)
from vangogh.admin.services.analytics.scopes import _WindowScope
from vangogh.common.db import get_session
from vangogh.common.errors import VangoghError
from vangogh.common.models import DataApp

_FROM = Query(default=None, alias="from", description="起始时间，缺省为 to 前 30 天")
_TO = Query(default=None, alias="to", description="结束时间（右开），缺省为当前时间")
_GRANULARITY = Query(default="day", description="分桶粒度")
_SESSION = Depends(get_session)


_ScopeT = TypeVar("_ScopeT", bound=_WindowScope)


def _reject_out_of_scope(request: Request, scope_cls: type[_WindowScope]) -> None:
    """收到本视角不接受的筛选参数就 400，绝不静默忽略。

    只拿 ANALYTICS_FILTER_KEYS 里的键做判定——分页、缓存串之类的无关参数不该
    被这道守卫误伤。
    """
    got = set(request.query_params) & ANALYTICS_FILTER_KEYS
    extra = got - scope_cls.ACCEPTS
    if extra:
        raise VangoghError(
            "UNSUPPORTED_FILTER",
            f"本视角不支持筛选参数 {sorted(extra)}",
            400,
            details={"unsupported": sorted(extra), "accepts": sorted(scope_cls.ACCEPTS)},
        )


def _build(
    request: Request,
    scope_cls: type[_ScopeT],
    from_ts: datetime | None,
    to_ts: datetime | None,
    granularity: Granularity,
    **dims: Any,
) -> _ScopeT:
    """校验越界参数 + 归一化时间窗 + 构造 scope，三件事一次做完。

    合成一个动作是有意的：守卫曾经是每个依赖工厂各自"记得"调一次，第五个视角
    的作者漏写那一行，该视角就完全没有守卫，且没有任何测试会发现。现在漏掉
    ``_build`` 的表现是 scope 压根构造不出来——不可能静默。
    """
    _reject_out_of_scope(request, scope_cls)
    start, end = parse_window(from_ts, to_ts)
    return scope_cls(start=start, end=end, granularity=granularity, **dims)


async def client_scope(
    request: Request,
    from_ts: datetime | None = _FROM,
    to_ts: datetime | None = _TO,
    granularity: Granularity = _GRANULARITY,
    role_code: str | None = Query(default=None, description="按角色包 code 过滤"),
) -> ClientScope:
    return _build(
        request, ClientScope, from_ts, to_ts, granularity, role_code=role_code
    )


async def data_app_scope(
    request: Request,
    from_ts: datetime | None = _FROM,
    to_ts: datetime | None = _TO,
    granularity: Granularity = _GRANULARITY,
    app_code: str | None = Query(default=None, description="下钻到单个应用"),
    session: AsyncSession = _SESSION,
) -> DataAppScope:
    app_id = None
    if app_code:
        # 不存在就 404，而不是返回一片空数据——「筛了个不存在的应用」与
        # 「这个应用窗口内没调用」是两件事，运营需要能分开。
        app_id = (
            await session.execute(select(DataApp.id).where(DataApp.code == app_code))
        ).scalar_one_or_none()
        if app_id is None:
            raise VangoghError("DATA_APP_NOT_FOUND", f"数据应用 {app_code} 不存在", 404)
    return _build(
        request,
        DataAppScope,
        from_ts,
        to_ts,
        granularity,
        app_id=app_id,
        app_code=app_code,
    )


async def flywheel_scope(
    request: Request,
    from_ts: datetime | None = _FROM,
    to_ts: datetime | None = _TO,
    granularity: Granularity = _GRANULARITY,
) -> FlywheelScope:
    return _build(request, FlywheelScope, from_ts, to_ts, granularity)


async def ops_scope(
    request: Request,
    from_ts: datetime | None = _FROM,
    to_ts: datetime | None = _TO,
    granularity: Granularity = _GRANULARITY,
    actor: str | None = Query(default=None, description="按运营账号过滤"),
) -> OpsScope:
    return _build(request, OpsScope, from_ts, to_ts, granularity, actor=actor)
