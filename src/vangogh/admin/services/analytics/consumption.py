"""内容消费维度：表热度 / 模板用量 / 错误码分布。

两个视角共用这三块，但 WHERE 条件由传进来的 scope 给死，语义因此不同：
client lens 回答「分析师查了哪些表」，data_app lens 回答「对外应用打了哪些表」。
共用实现、不共用口径——这正是把来源做成类型而不是参数的好处。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import and_, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.models import AuditLog

from .metrics import _ms, _ok_sum
from .scopes import ClientScope, DataAppScope

HOTNESS_LIMIT = 20
ERROR_TOP_N = 10

# 以下三块审计日志口径与资产全景图的边权（graph_usage）共用，只在这里定义一次。
TEMPLATE_TOOLS = ("run_template_sql", "api.run_template")
# audit_log.tables 是 JSON 数组：MySQL 8 的 JSON_TABLE 在库内展开成 jt.tbl。
AUDIT_TABLES_FROM = (
    " FROM vangogh_audit_log,"
    " JSON_TABLE(vangogh_audit_log.tables, '$[*]'"
    " COLUMNS (tbl VARCHAR(128) PATH '$')) AS jt"
)


def template_code_expr():
    """模板 code 存在 audit_log.details.template_code。"""
    return func.json_unquote(func.json_extract(AuditLog.details, "$.template_code"))


async def _table_hotness(
    session: AsyncSession, scope: ClientScope | DataAppScope
) -> list[dict[str, Any]]:
    """业务表被查频次排行。

    ``audit_log.tables`` 是 JSON 数组，用 MySQL 8 的 JSON_TABLE 在库内展开，
    避免把窗口内所有取数行拉回进程再展开。
    """
    # WHERE 整条来自 scope，不在这里挑着拼。曾经只投影了「来源」一个维度，于是
    # DataAppScope 的 app_id 收窄与 dry_run 排除在这条裸 SQL 里静默失效——按单个
    # 应用筛选时，表热度照样列出所有应用的表，而同页的概览是筛过的。
    where_sql, params = scope.where_sql()
    sql = (
        "SELECT jt.tbl AS table_name, COUNT(*) AS calls,"
        " SUM(vangogh_audit_log.ok) AS ok_calls"
        + AUDIT_TABLES_FROM
        + f" WHERE {where_sql} AND vangogh_audit_log.tables IS NOT NULL"
        " GROUP BY jt.tbl ORDER BY calls DESC LIMIT :limit"
    )
    params["limit"] = HOTNESS_LIMIT
    rows = (await session.execute(text(sql), params)).all()
    return [
        {
            "table_name": r.table_name,
            "calls": int(r.calls or 0),
            "ok_calls": int(r.ok_calls or 0),
        }
        for r in rows
    ]


async def _template_usage(
    session: AsyncSession, scope: ClientScope | DataAppScope
) -> list[dict[str, Any]]:
    """SQL 模板调用排行。"""
    code = template_code_expr()
    conds = scope.conds()
    conds.append(AuditLog.tool.in_(TEMPLATE_TOOLS))
    conds.append(code.isnot(None))
    rows = (
        await session.execute(
            select(
                code.label("template_code"),
                func.count().label("calls"),
                _ok_sum().label("ok_calls"),
                func.avg(AuditLog.latency_ms).label("avg_latency_ms"),
            )
            .where(and_(*conds))
            .group_by(code)
            .order_by(func.count().desc())
            .limit(HOTNESS_LIMIT)
        )
    ).all()
    return [
        {
            "template_code": r.template_code,
            "calls": int(r.calls or 0),
            "ok_calls": int(r.ok_calls or 0),
            "avg_latency_ms": _ms(r.avg_latency_ms),
        }
        for r in rows
    ]


async def _error_distribution(
    session: AsyncSession, scope: ClientScope | DataAppScope
) -> list[dict[str, Any]]:
    conds = scope.conds()
    conds.append(AuditLog.ok == 0)
    rows = (
        await session.execute(
            select(
                AuditLog.err_code,
                # 标签避开 "count"：Row 自带同名的序列方法，虽然当前 SQLAlchemy
                # 让标签优先，但没必要押在这个实现细节上
                func.count().label("cnt"),
                func.count(func.distinct(AuditLog.token_hash)).label("affected_users"),
            )
            .where(and_(*conds))
            .group_by(AuditLog.err_code)
            .order_by(func.count().desc())
            .limit(ERROR_TOP_N)
        )
    ).all()
    return [
        {
            "err_code": r.err_code or "(未分类)",
            "count": int(r.cnt or 0),
            "affected_users": int(r.affected_users or 0),
        }
        for r in rows
    ]


async def content(
    session: AsyncSession, scope: ClientScope | DataAppScope
) -> dict[str, Any]:
    """内容消费三板块的装配。两个视角共用——WHERE 由 scope 给死，语义各自不同。

    装配放在这里而不是各 lens 里：曾经 client lens 有一份、data-apps 路由手抄了
    第二份，两份已经分叉（一份带 ``window`` 键、一份没有），而前端两者共用同一个
    TS 类型。
    """
    hotness = await _table_hotness(session, scope)
    templates = await _template_usage(session, scope)
    errors = await _error_distribution(session, scope)
    return {
        "table_hotness": hotness,
        "template_usage": templates,
        "errors": errors,
        "window": {"from": scope.start.isoformat(), "to": scope.end.isoformat()},
        "has_data": {
            "table_hotness": bool(hotness),
            "template_usage": bool(templates),
            "errors": bool(errors),
        },
    }
