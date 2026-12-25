"""「我的使用摘要」：把一个 token 近期的取数审计聚合成客户端梳理个人偏好用的素材。

查询与聚合都在这里；``mcp_handlers.get_usage_digest`` 只是薄封装。
在 Python 里聚合而不是写 JSON_TABLE：``tables`` 是 JSON 数组，裸 SQL 展开踩过坑
（见 common/audit_source 的说明），而单个用户窗口内的行数有 SCAN_LIMIT 兜着。
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.audit_source import CallSource, sa_conds
from vangogh.common.hashing import canonical_json, sha256_hex
from vangogh.common.models import AuditLog
from vangogh.common.timebase import now_db

#: 一次最多扫多少条审计（按时间倒序取），以及返回体的各项上限。
SCAN_LIMIT = 2000
TOP_N = 15
SQL_SAMPLE_CHARS = 800
SQL_TOTAL_CHARS = 20000
PARAM_VALUE_CHARS = 60
TOOLS = ("run_query", "run_template_sql")


def build_usage_digest(
    rows: Iterable[Any], *, days: int, max_sql_samples: int, scan_limit: int = SCAN_LIMIT
) -> dict[str, Any]:
    """把一批审计行（按时间倒序）聚合成使用摘要。纯函数，便于单测。

    details 里只取 sql / template_code / params 三个键，其余（请求元信息、数据源）不外带。
    """
    rows = list(rows)
    by_role: Counter[str] = Counter()
    by_table: Counter[str] = Counter()
    by_tool: Counter[str] = Counter()
    tpl_calls: Counter[str] = Counter()
    tpl_params: dict[str, dict[str, Counter[str]]] = {}
    samples: dict[str, dict[str, Any]] = {}
    for row in rows:
        by_tool[row.tool] += 1
        if row.role_code:
            by_role[row.role_code] += 1
        # 一次调用里同一张表出现多次（自连接）只算一次，与审计中心的「常用表」口径一致
        by_table.update({t for t in row.tables or [] if isinstance(t, str)})
        details = row.details if isinstance(row.details, dict) else {}
        code = details.get("template_code")
        if isinstance(code, str) and code:
            tpl_calls[code] += 1
            params = details.get("params")
            # truncate_params 超限时存的是 {"_truncated", "_preview"}，不是真实入参
            if isinstance(params, dict) and not params.get("_truncated"):
                per = tpl_params.setdefault(code, {})
                for key, value in params.items():
                    text = value if isinstance(value, str) else canonical_json(value)
                    if len(text) <= PARAM_VALUE_CHARS:
                        per.setdefault(str(key), Counter())[text] += 1
        sql = details.get("sql")
        if isinstance(sql, str) and sql.strip():
            key = row.payload_hash or sha256_hex(sql)
            item = samples.get(key)
            if item is None:
                # rows 按时间倒序，首次遇到的就是最近一次
                samples[key] = {
                    "sql": sql, "count": 1, "role_code": row.role_code,
                    "template_code": code if isinstance(code, str) else None,
                    "last_ts": row.ts.isoformat() if row.ts else None,
                }
            else:
                item["count"] += 1

    def top(counter: Counter[str], key: str) -> list[dict[str, Any]]:
        return [{key: name, "calls": n} for name, n in counter.most_common(TOP_N)]

    templates = [
        {
            "template_code": code, "calls": n,
            "top_params": {
                name: [{"value": v, "calls": c} for v, c in values.most_common(3)]
                for name, values in sorted((tpl_params.get(code) or {}).items())
            },
        }
        for code, n in tpl_calls.most_common(TOP_N)
    ]

    # 样本：出现次数多的优先，同次数取最近的；单条与总量都有上限
    sql_samples: list[dict[str, Any]] = []
    budget = SQL_TOTAL_CHARS
    for item in sorted(samples.values(), key=lambda it: (it["count"], it["last_ts"] or ""), reverse=True):
        out = {**item, "sql": item["sql"][:SQL_SAMPLE_CHARS]}
        if len(sql_samples) >= max_sql_samples or len(out["sql"]) > budget:
            break
        if len(item["sql"]) > SQL_SAMPLE_CHARS:
            out["clipped"] = True
        budget -= len(out["sql"])
        sql_samples.append(out)

    return {
        "days": days,
        "total_calls": len(rows),
        "scan_limit": scan_limit,
        "capped": len(rows) >= scan_limit,
        "by_tool": top(by_tool, "tool"),
        "by_role": top(by_role, "role_code"),
        "by_table": top(by_table, "table"),
        "by_template": templates,
        "distinct_sql": len(samples),
        "sql_samples": sql_samples,
    }


async def load_usage_digest(
    session: AsyncSession, token_hash: str, *, days: int, max_sql_samples: int
) -> dict[str, Any]:
    """某个 token 最近 N 天经客户端（MCP 链路）成功取数的使用摘要。

    审计按 token_hash 记，换发 token 后之前的记录不会带过来。
    """
    result = await session.execute(
        select(
            AuditLog.role_code, AuditLog.tool, AuditLog.payload_hash,
            AuditLog.tables, AuditLog.details, AuditLog.ts,
        )
        .where(AuditLog.token_hash == token_hash)
        .where(AuditLog.ts >= now_db() - timedelta(days=days))
        .where(AuditLog.tool.in_(TOOLS))
        .where(AuditLog.ok == 1)
        .where(*sa_conds(CallSource.CLIENT))
        .order_by(AuditLog.ts.desc())
        .limit(SCAN_LIMIT)
    )
    return build_usage_digest(result.all(), days=days, max_sql_samples=max_sql_samples)
