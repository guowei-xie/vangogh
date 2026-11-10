"""资产全景图的热度数据：按「谁 × 用了什么」聚合审计日志。

与 :mod:`consumption` 的排行榜不同，这里要的是**全量边权**（不截 Top N），
且主体按 token_hash / data_app_id 分组——图上每条「使用」边都对应一行。

WHERE 一律来自 scope（client / data_app 两个视角各自给死来源），理由同
consumption：视角知道的条件必须整条给出去，不能由调用方挑着拼。
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy import and_, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.models import AuditLog

from .consumption import AUDIT_TABLES_FROM, TEMPLATE_TOOLS, template_code_expr
from .scopes import ClientScope, DataAppScope


@dataclass
class GraphUsage:
    """窗口内调用量。键都是图上能直接对上节点的业务标识。"""

    # (token_hash, role_code) -> calls
    user_role: dict[tuple[str, str], int] = field(default_factory=dict)
    # (token_hash, template_code) -> calls
    user_template: dict[tuple[str, str], int] = field(default_factory=dict)
    # (token_hash, table_name) -> calls
    user_table: dict[tuple[str, str], int] = field(default_factory=dict)
    # data_app_id -> calls
    app_calls: dict[int, int] = field(default_factory=dict)
    # (data_app_id, template_code) -> calls
    app_template: dict[tuple[int, str], int] = field(default_factory=dict)
    # (data_app_id, table_name) -> calls
    app_table: dict[tuple[int, str], int] = field(default_factory=dict)

    def user_calls(self) -> dict[str, int]:
        """token_hash -> 窗口内带角色的调用总数（用户节点大小）。"""
        out: dict[str, int] = defaultdict(int)
        for (th, _rc), n in self.user_role.items():
            out[th] += n
        return dict(out)


async def _template_counts(
    session: AsyncSession, scope: ClientScope | DataAppScope, key_col
) -> dict[tuple, int]:
    """SQL 模板调用按 (key_col, 模板 code) 计数。"""
    code = template_code_expr()
    rows = (
        await session.execute(
            select(key_col, code, func.count())
            .where(
                and_(
                    *scope.conds(),
                    key_col.isnot(None),
                    AuditLog.tool.in_(TEMPLATE_TOOLS),
                    code.isnot(None),
                )
            )
            .group_by(key_col, code)
        )
    ).all()
    return {(k, c): int(n) for k, c, n in rows}


async def _json_table_counts(
    session: AsyncSession, scope: ClientScope | DataAppScope, key_col: str
) -> dict[tuple, int]:
    """``audit_log.tables`` JSON 数组库内展开后按 (key_col, 表名) 计数。"""
    where_sql, params = scope.where_sql()
    sql = (
        f"SELECT vangogh_audit_log.{key_col} AS k, jt.tbl AS table_name, COUNT(*) AS calls"
        + AUDIT_TABLES_FROM
        + f" WHERE {where_sql} AND vangogh_audit_log.tables IS NOT NULL"
        f" AND vangogh_audit_log.{key_col} IS NOT NULL"
        f" GROUP BY vangogh_audit_log.{key_col}, jt.tbl"
    )
    rows = (await session.execute(text(sql), params)).all()
    return {(r.k, r.table_name): int(r.calls or 0) for r in rows}


async def load_graph_usage(
    session: AsyncSession,
    client: ClientScope,
    data_app: DataAppScope | None,
) -> GraphUsage:
    """``data_app=None`` 表示不取对外应用用量（绑定角色包的运营看不到数据应用）。"""
    usage = GraphUsage()

    rows = (
        await session.execute(
            select(AuditLog.token_hash, AuditLog.role_code, func.count())
            .where(
                and_(
                    *client.conds(),
                    AuditLog.token_hash.isnot(None),
                    AuditLog.role_code.isnot(None),
                )
            )
            .group_by(AuditLog.token_hash, AuditLog.role_code)
        )
    ).all()
    usage.user_role = {(th, rc): int(n) for th, rc, n in rows}

    usage.user_template = await _template_counts(session, client, AuditLog.token_hash)
    usage.user_table = await _json_table_counts(session, client, "token_hash")

    if data_app is None:
        return usage

    rows = (
        await session.execute(
            select(AuditLog.data_app_id, func.count())
            .where(and_(*data_app.conds(), AuditLog.data_app_id.isnot(None)))
            .group_by(AuditLog.data_app_id)
        )
    ).all()
    usage.app_calls = {int(a): int(n) for a, n in rows}

    usage.app_template = {
        (int(a), c): n
        for (a, c), n in (
            await _template_counts(session, data_app, AuditLog.data_app_id)
        ).items()
    }
    usage.app_table = {
        (int(a), t): n
        for (a, t), n in (
            await _json_table_counts(session, data_app, "data_app_id")
        ).items()
    }
    return usage
