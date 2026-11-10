"""后台运营动作：归审计中心（/audit/summary），不在分析看板里。

三条理由都是结构性的，不是口味：

1. **它没有"用量"语义**。``plugin_build`` 的次数不表达任何资源消耗，把它和取数
   调用画在同一根折线上只会误导。
2. **它的实体是运营账号**，不是被服务的对象。分析看板回答「我们服务得怎么样」，
   运营动作回答「我们自己做了什么」——后者是审计中心的天职。
3. 它曾经在 SQL 侧根本无法与 unknown 分开。现在能了（按 tool 命名空间判定），
   但一个刚刚才变得可分的分类，不该继续出现在"分析"的筛选器里。

权限走 ``audit.read`` 而不是 ``analytics.read``：只做反馈的运营不该因为想看
自己的操作记录而被要求分析权限。
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.services import user_display
from vangogh.common.models import AuditLog
from vangogh.common.timebase import now_db

from .metrics import _iso, _ms, _ok_sum, _rate
from .notes import as_meta
from .scopes import OpsScope
from .window import _bucket_expr, fill_buckets


async def summary(session: AsyncSession, scope: OpsScope) -> dict[str, Any]:
    """运营动作概览：趋势 + 按动作类型 + 按操作人。"""
    bucket = _bucket_expr(scope.granularity)
    conds = scope.conds()

    rows = (
        await session.execute(
            select(
                bucket.label("bucket"),
                func.count().label("actions"),
                _ok_sum().label("ok_actions"),
            )
            .where(and_(*conds))
            .group_by(bucket)
            .order_by(bucket)
        )
    ).all()
    by_key = {
        _iso(r.bucket): {
            "actions": int(r.actions or 0),
            "ok_actions": int(r.ok_actions or 0),
        }
        for r in rows
    }
    series = fill_buckets(
        by_key,
        scope.start,
        scope.end,
        scope.granularity,
        {"actions": 0, "ok_actions": 0},
    )

    by_tool = [
        {
            "tool": r.tool,
            "actions": int(r.actions or 0),
            "ok_rate": _rate(int(r.ok_actions or 0), int(r.actions or 0)),
            "avg_latency_ms": _ms(r.avg_latency_ms),
        }
        for r in (
            await session.execute(
                select(
                    AuditLog.tool,
                    func.count().label("actions"),
                    _ok_sum().label("ok_actions"),
                    func.avg(AuditLog.latency_ms).label("avg_latency_ms"),
                )
                .where(and_(*conds))
                .group_by(AuditLog.tool)
                .order_by(func.count().desc())
            )
        ).all()
    ]

    # 操作人从 details.actor 取。它不是列，没有索引——但 admin 行的量级是
    # 「运营手点出来的」，与取数行差几个数量级，全表扫这一小撮可以接受。
    actor = AuditLog.details["actor"].as_string()
    actor_rows = (
        await session.execute(
            select(actor.label("actor"), func.count().label("actions"))
            .where(and_(*conds))
            .group_by(actor)
            .order_by(func.count().desc())
        )
    ).all()
    # actor 存的是 username（可能是 lark_xxx 这种不可读的），展示层换成真名。
    actor_names = await user_display.resolve_display_names(
        session, [r.actor for r in actor_rows]
    )
    by_actor = [
        {
            "actor": r.actor or user_display.UNRECORDED,
            "actor_display": (
                user_display.label(r.actor, actor_names) or user_display.UNRECORDED
            ),
            "actions": int(r.actions or 0),
        }
        for r in actor_rows
    ]

    total = sum(int(r.actions or 0) for r in rows)
    return {
        "series": series,
        "summary": {
            "actions": total,
            "active_operators": len(
                [a for a in by_actor if a["actor"] != user_display.UNRECORDED]
            ),
        },
        "by_tool": by_tool,
        "by_actor": by_actor,
        "window": {"from": scope.start.isoformat(), "to": scope.end.isoformat()},
        # 与 analytics 各视角同一个位置。曾经这里把 has_data 放在顶层、analytics
        # 放在 meta 里，前端因此得为两种形状各写一份判空。
        "meta": as_meta(
            notes=[],
            has_data={
                "series": bool(by_key),
                "by_tool": bool(by_tool),
                "by_actor": bool(by_actor),
            },
        ),
    }


async def pulse(session: AsyncSession, *, hours: int = 24) -> dict[str, Any]:
    """全链路调用总量，给工作台的容量参考卡用。

    这是唯一一个跨来源合计的口径，而且**只合计"调用次数"**——那个词跨来源同义
    （一次调用就是一次调用）。「活跃」类指标坚决不合并：把 3 个人 + 5 把 API Key
    + 12 次运营点击加成 20，这个 20 不表达任何东西，旧版的 source=all 干的正是
    这件事。
    """
    end = now_db()
    start = end - timedelta(hours=hours)
    r = (
        await session.execute(
            select(
                func.count().label("calls"),
                _ok_sum().label("ok_calls"),
            ).where(AuditLog.ts >= start, AuditLog.ts < end)
        )
    ).one()
    calls = int(r.calls or 0)
    return {
        "hours": hours,
        "calls": calls,
        "ok_calls": int(r.ok_calls or 0),
        "failed_calls": calls - int(r.ok_calls or 0),
        "window": {"from": start.isoformat(), "to": end.isoformat()},
    }
