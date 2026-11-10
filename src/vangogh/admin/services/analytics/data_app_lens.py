"""对外数据应用视角：实体是「应用 / API Key」，没有"人"的概念。

两处与 client lens 的关键差异，都不是口味问题：

1. **指标名不叫 user**。``token_hash`` 这一列在对外链路里存的是 API Key 的
   hash（``external_api/routes._actor`` 复用了同一列），所以旧看板的「活跃用户」
   在这个来源下其实是「活跃 API Key 数」——通常是个位数且几乎不变，而它顶着
   「活跃用户」的标题。这里叫 ``active_api_keys``，另给 ``active_apps``
   （``COUNT(DISTINCT data_app_id)``）——那才是运营真正想问的"有几个应用在用"，
   也是旧看板完全缺失的那个数。
2. **取数调用与元数据调用分开算**。``/me`` `/tables` 这些接口是后补的埋点
   （见 [audit] log_external_meta），打开时会造成一次调用量台阶。主 KPI 用
   ``query_calls`` 就能让台阶只落在副指标 ``meta_calls`` 上。

单应用下钻（给 :func:`overview` 传 ``app_code``）与应用详情页共用同一份实现，取代原先
``data_app_svc.aggregate_stats`` 那套并行的日聚合——那份不补零、无时间窗守卫、
指标更少，两处口径本来就对不上。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.models import AuditLog, DataApp

from .metrics import _iso, _ms, _ok_sum, _rate, _round1, _slow_sum
from .scopes import DataAppScope
from .window import _bucket_expr, fill_buckets

#: 取数类 tool——对外链路真正"用掉"业务库资源的那两个。
QUERY_TOOLS = ("api.query", "api.run_template")

APP_RANK_LIMIT = 20


def _query_calls_sum() -> Any:
    """取数调用计数。

    用 case 而不是 func.if_：后者会被编译成 ``if_(...)``，不是 MySQL 的 IF()。
    与 metrics._slow_sum 保持同一种写法。
    """
    return func.sum(case((AuditLog.tool.in_(QUERY_TOOLS), 1), else_=0))


async def overview(session: AsyncSession, scope: DataAppScope) -> dict[str, Any]:
    """跨应用横比：趋势 + 汇总 + 应用排行。"""
    bucket = _bucket_expr(scope.granularity)
    conds = scope.conds()

    rows = (
        await session.execute(
            select(
                bucket.label("bucket"),
                func.count().label("calls"),
                _query_calls_sum().label("query_calls"),
                _ok_sum().label("ok_calls"),
                func.count(func.distinct(AuditLog.data_app_id)).label("active_apps"),
                func.count(func.distinct(AuditLog.token_hash)).label("active_api_keys"),
                func.avg(AuditLog.latency_ms).label("avg_latency_ms"),
                _slow_sum().label("slow_calls"),
                func.sum(AuditLog.rows_returned).label("rows_returned"),
            )
            .where(and_(*conds))
            .group_by(bucket)
            .order_by(bucket)
        )
    ).all()

    by_key = {
        _iso(r.bucket): {
            "calls": int(r.calls or 0),
            "query_calls": int(r.query_calls or 0),
            "meta_calls": int(r.calls or 0) - int(r.query_calls or 0),
            "ok_calls": int(r.ok_calls or 0),
            "active_apps": int(r.active_apps or 0),
            "active_api_keys": int(r.active_api_keys or 0),
            "avg_latency_ms": _ms(r.avg_latency_ms),
            "slow_calls": int(r.slow_calls or 0),
            "rows_returned": int(r.rows_returned or 0),
        }
        for r in rows
    }
    zero = {
        "calls": 0,
        "query_calls": 0,
        "meta_calls": 0,
        "ok_calls": 0,
        "active_apps": 0,
        "active_api_keys": 0,
        "avg_latency_ms": None,
        "slow_calls": 0,
        "rows_returned": 0,
    }
    series = fill_buckets(by_key, scope.start, scope.end, scope.granularity, zero)

    summary = await _window_summary(session, scope)
    ranking = await _app_ranking(session, scope)
    return {
        "series": series,
        "summary": summary,
        "ranking": ranking,
        "window": {"from": scope.start.isoformat(), "to": scope.end.isoformat()},
        # 板块级 has_data：补零之后前端分不出「全零」与「无数据」，只有这里知道。
        "has_data": {"series": bool(by_key), "ranking": bool(ranking)},
    }


async def _window_summary(
    session: AsyncSession, scope: DataAppScope
) -> dict[str, Any]:
    """整窗汇总。活跃应用/Key 必须整窗去重算，不能把分桶结果相加。"""
    r = (
        await session.execute(
            select(
                func.count().label("calls"),
                _query_calls_sum().label("query_calls"),
                _ok_sum().label("ok_calls"),
                func.count(func.distinct(AuditLog.data_app_id)).label("active_apps"),
                func.count(func.distinct(AuditLog.token_hash)).label("active_api_keys"),
                func.avg(AuditLog.latency_ms).label("avg_latency_ms"),
                func.max(AuditLog.latency_ms).label("max_latency_ms"),
                _slow_sum().label("slow_calls"),
                func.sum(AuditLog.rows_returned).label("rows_returned"),
            ).where(and_(*scope.conds()))
        )
    ).one()
    calls = int(r.calls or 0)
    query_calls = int(r.query_calls or 0)
    ok_calls = int(r.ok_calls or 0)
    active_apps = int(r.active_apps or 0)
    return {
        "calls": calls,
        "query_calls": query_calls,
        "meta_calls": calls - query_calls,
        "ok_calls": ok_calls,
        "ok_rate": _rate(ok_calls, calls),
        "active_apps": active_apps,
        "active_api_keys": int(r.active_api_keys or 0),
        "calls_per_app": _round1(query_calls / active_apps) if active_apps else None,
        "avg_latency_ms": _ms(r.avg_latency_ms),
        "max_latency_ms": int(r.max_latency_ms) if r.max_latency_ms else None,
        "slow_calls": int(r.slow_calls or 0),
        "rows_returned": int(r.rows_returned or 0),
    }


async def _app_ranking(
    session: AsyncSession, scope: DataAppScope
) -> list[dict[str, Any]]:
    """各应用用量对比。这是「data_app 视角无法下钻」的正解。"""
    rows = (
        await session.execute(
            select(
                AuditLog.data_app_id,
                func.count().label("calls"),
                _query_calls_sum().label("query_calls"),
                _ok_sum().label("ok_calls"),
                func.count(func.distinct(AuditLog.token_hash)).label("active_api_keys"),
                func.avg(AuditLog.latency_ms).label("avg_latency_ms"),
                func.sum(AuditLog.rows_returned).label("rows_returned"),
                func.max(AuditLog.ts).label("last_called_at"),
            )
            .where(and_(*scope.conds()))
            .group_by(AuditLog.data_app_id)
            .order_by(func.count().desc())
            .limit(APP_RANK_LIMIT)
        )
    ).all()
    if not rows:
        return []
    # code / name 一次批量取回，避免逐行 N+1
    meta = {
        r.id: (r.code, r.name)
        for r in (
            await session.execute(
                select(DataApp.id, DataApp.code, DataApp.name).where(
                    DataApp.id.in_([r.data_app_id for r in rows])
                )
            )
        ).all()
    }
    total = sum(int(r.calls or 0) for r in rows)
    out: list[dict[str, Any]] = []
    for r in rows:
        code, name = meta.get(r.data_app_id, (None, None))
        calls = int(r.calls or 0)
        ok_calls = int(r.ok_calls or 0)
        out.append(
            {
                "app_id": r.data_app_id,
                "app_code": code or f"(应用 #{r.data_app_id})",
                "app_name": name,
                "calls": calls,
                "query_calls": int(r.query_calls or 0),
                "ok_calls": ok_calls,
                "ok_rate": _rate(ok_calls, calls),
                "share": _rate(calls, total),
                "active_api_keys": int(r.active_api_keys or 0),
                "avg_latency_ms": _ms(r.avg_latency_ms),
                "rows_returned": int(r.rows_returned or 0),
                "last_called_at": (
                    r.last_called_at.isoformat() if r.last_called_at else None
                ),
            }
        )
    return out


async def endpoints(session: AsyncSession, scope: DataAppScope) -> dict[str, Any]:
    """按 tool 的接口调用构成。

    对外链路的 tool 名自成一个 ``api.*`` 空间，与客户端 MCP 工具名不可跨来源
    比较——这也是为什么两个视角各有各的「工具」板块，而不是共用一张排行。
    """
    rows = (
        await session.execute(
            select(
                AuditLog.tool,
                func.count().label("calls"),
                _ok_sum().label("ok_calls"),
                func.avg(AuditLog.latency_ms).label("avg_latency_ms"),
                func.sum(AuditLog.rows_returned).label("rows_returned"),
            )
            .where(and_(*scope.conds()))
            .group_by(AuditLog.tool)
            .order_by(func.count().desc())
        )
    ).all()
    total = sum(int(r.calls or 0) for r in rows)
    ranking = [
        {
            "tool": r.tool,
            "kind": "query" if r.tool in QUERY_TOOLS else "meta",
            "calls": int(r.calls or 0),
            "ok_rate": _rate(int(r.ok_calls or 0), int(r.calls or 0)),
            "share": _rate(int(r.calls or 0), total),
            "avg_latency_ms": _ms(r.avg_latency_ms),
            "rows_returned": int(r.rows_returned or 0),
        }
        for r in rows
    ]
    return {"ranking": ranking, "has_data": {"ranking": bool(ranking)}}
