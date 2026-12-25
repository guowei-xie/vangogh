"""分析师客户端视角：实体是「人」（一个 token 约等于一个分析师）。

指标名里一律不出现 "user"。"user" 在本系统同时指分析师、对外应用的 API Key 和
后台运营账号，同一个 ``active_users`` 字段在三种来源下是三种东西——那是「切到
数据应用后看板货不对版」的语言学根源。本视角一律叫「分析师」（analyst）。

筛选由 :class:`ClientScope` 给死：来源恒为 client（类型自己知道，不再由字符串
参数指定），role_code 真的生效（旧代码在角色维度上硬传 None，选了角色包仍画
全部 lane）。
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.audit_source import CallSource, sa_conds
from vangogh.common.models import (
    AuditLog,
    RolePack,
    RolePackVersion,
    Token,
    TokenRolePack,
)
from vangogh.common.timebase import db_to_utc, now_db, utc_iso

from .metrics import _delta_pct, _iso, _ms, _ok_sum, _rate, _round1, _slow_sum
from .scopes import ClientScope
from .window import (
    _bucket_expr,
    _bucket_key_of,
    _bucket_keys,
    fill_buckets,
)

# 「闲置 token」判定阈值（天）。固定值，不随所选时间窗变化——板块头会标注这点。
IDLE_DAYS = 30
# 工具构成堆叠图的 lane 数上限——再多就糊成一团，尾部并进「其他」。
TOOL_SERIES_TOP_N = 6
TOP_USERS_LIMIT = 20
RETENTION_WEEKS = 4


async def overview(
    session: AsyncSession, scope: ClientScope
) -> dict[str, Any]:
    """调用量 / 活跃用户 / 成功率 / 耗时的分桶趋势 + 汇总 + 环比。"""
    bucket = _bucket_expr(scope.granularity)
    conds = scope.conds()

    rows = (
        await session.execute(
            select(
                bucket.label("bucket"),
                func.count().label("calls"),
                _ok_sum().label("ok_calls"),
                func.count(func.distinct(AuditLog.token_hash)).label("active_analysts"),
                func.avg(AuditLog.latency_ms).label("avg_latency_ms"),
                func.max(AuditLog.latency_ms).label("max_latency_ms"),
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
            "ok_calls": int(r.ok_calls or 0),
            "active_analysts": int(r.active_analysts or 0),
            "avg_latency_ms": _ms(r.avg_latency_ms),
            "max_latency_ms": int(r.max_latency_ms) if r.max_latency_ms else None,
            "slow_calls": int(r.slow_calls or 0),
            "rows_returned": int(r.rows_returned or 0),
        }
        for r in rows
    }
    zero = {
        "calls": 0,
        "ok_calls": 0,
        "active_analysts": 0,
        "avg_latency_ms": None,
        "max_latency_ms": None,
        "slow_calls": 0,
        "rows_returned": 0,
    }
    series = fill_buckets(by_key, scope.start, scope.end, scope.granularity, zero)

    summary = await _window_summary(session, scope)
    # 环比：紧邻的上一个等长周期
    span = scope.end - scope.start
    prev = await _window_summary(
        session, replace(scope, start=scope.start - span, end=scope.start)
    )
    return {
        "series": series,
        "summary": summary,
        # has_data 必须在 fill_buckets 补零**之前**判定：补完之后前端看到的是
        # 一条完整的全零线，再也分不出「窗口内没有调用」与「调用数确实是 0」。
        "has_data": {"series": bool(by_key), "summary": summary["calls"] > 0},
        "compare": {
            "previous": prev,
            "calls_delta_pct": _delta_pct(summary["calls"], prev["calls"]),
            "active_analysts_delta_pct": _delta_pct(
                summary["active_analysts"], prev["active_analysts"]
            ),
        },
        "window": {"from": scope.start.isoformat(), "to": scope.end.isoformat()},
    }


async def _window_summary(
    session: AsyncSession, scope: ClientScope
) -> dict[str, Any]:
    """整窗汇总。活跃用户必须整窗去重算，不能把分桶结果相加。"""
    r = (
        await session.execute(
            select(
                func.count().label("calls"),
                _ok_sum().label("ok_calls"),
                func.count(func.distinct(AuditLog.token_hash)).label("active_analysts"),
                func.avg(AuditLog.latency_ms).label("avg_latency_ms"),
                func.max(AuditLog.latency_ms).label("max_latency_ms"),
                _slow_sum().label("slow_calls"),
                func.sum(AuditLog.rows_returned).label("rows_returned"),
                # 归因覆盖：会话启动类的元数据工具（list_role_packs /
                # get_system_agent / 偏好类）的请求体里没有 role_code 字段，埋点
                # 也就没得填。它们因此不进角色维度——旧版没人知道这件事，只看到
                # 「角色包 Tab 的合计比总调用少一截」。这两个数把差额摆到明面上。
                func.sum(
                    case((AuditLog.role_code.isnot(None), 1), else_=0)
                ).label("role_attributed_calls"),
            ).where(and_(*scope.conds()))
        )
    ).one()
    calls = int(r.calls or 0)
    ok_calls = int(r.ok_calls or 0)
    active_analysts = int(r.active_analysts or 0)
    attributed = int(r.role_attributed_calls or 0)
    return {
        "calls": calls,
        "ok_calls": ok_calls,
        "ok_rate": _rate(ok_calls, calls),
        "unattributed_calls": calls - attributed,
        "active_analysts": active_analysts,
        "calls_per_analyst": _round1(calls / active_analysts) if active_analysts else None,
        "avg_latency_ms": _ms(r.avg_latency_ms),
        "max_latency_ms": int(r.max_latency_ms) if r.max_latency_ms else None,
        "slow_calls": int(r.slow_calls or 0),
        "rows_returned": int(r.rows_returned or 0),
    }


async def tools_stats(
    session: AsyncSession, scope: ClientScope
) -> dict[str, Any]:
    """按工具的调用量排名 + Top N 工具的分桶堆叠序列（其余归入「其它」）。

    只发一条 ``GROUP BY bucket, tool``：排行是它按 tool 的再聚合，没有 DISTINCT
    参与，不必为此把同一个时间窗再扫一遍。
    """
    conds = scope.conds()
    bucket = _bucket_expr(scope.granularity)
    raw = (
        await session.execute(
            select(
                bucket.label("bucket"),
                AuditLog.tool,
                func.count().label("calls"),
                _ok_sum().label("ok_calls"),
                func.sum(AuditLog.latency_ms).label("latency_sum"),
                func.count(AuditLog.latency_ms).label("latency_n"),
            )
            .where(and_(*conds))
            .group_by(bucket, AuditLog.tool)
            .order_by(bucket)
        )
    ).all()

    agg: dict[str, dict[str, int]] = {}
    for r in raw:
        a = agg.setdefault(
            r.tool, {"calls": 0, "ok_calls": 0, "latency_sum": 0, "latency_n": 0}
        )
        a["calls"] += int(r.calls or 0)
        a["ok_calls"] += int(r.ok_calls or 0)
        a["latency_sum"] += int(r.latency_sum or 0)
        a["latency_n"] += int(r.latency_n or 0)

    grand_total = sum(a["calls"] for a in agg.values())
    by_calls = sorted(agg, key=lambda t: -agg[t]["calls"])
    ranking = [
        {
            "tool": tool,
            "calls": agg[tool]["calls"],
            "ok_calls": agg[tool]["ok_calls"],
            "ok_rate": _rate(agg[tool]["ok_calls"], agg[tool]["calls"]),
            # 加权还原平均耗时：分桶的 avg 不能直接平均
            "avg_latency_ms": _ms(agg[tool]["latency_sum"] / agg[tool]["latency_n"])
            if agg[tool]["latency_n"]
            else None,
            "share": _rate(agg[tool]["calls"], grand_total),
        }
        for tool in by_calls
    ]

    top_tools = by_calls[:TOOL_SERIES_TOP_N]
    keys = _bucket_keys(scope.start, scope.end, scope.granularity)
    lanes = [*top_tools, "其它"] if len(by_calls) > TOOL_SERIES_TOP_N else top_tools
    grid: dict[str, dict[str, int]] = {k: {lane: 0 for lane in lanes} for k in keys}
    for r in raw:
        k = _iso(r.bucket)
        if k not in grid:
            continue
        grid[k][r.tool if r.tool in top_tools else "其它"] += int(r.calls or 0)
    return {
        "ranking": ranking,
        "lanes": lanes,
        "series": [{"bucket": k, **grid[k]} for k in keys],
        "has_data": {"ranking": bool(ranking), "series": bool(lanes)},
    }


async def roles_stats(
    session: AsyncSession, scope: ClientScope
) -> dict[str, Any]:
    """各角色包的用量对比、分桶趋势、授权用户数与版本发布节点。

    版本发布节点供前端在趋势线上打标记，回答「新版本上线后用量/错误率怎么变」。
    """
    # 角色维度不再吃 role_code 筛选？—— 恰恰相反，现在吃了：
    # 旧代码这里硬传 None，选了角色包仍画全部 lane。
    conds = scope.conds()
    # 只认真实存在的角色包 code：对外取数链路会把 "app:<应用 code>" 写进同一列
    # （见 external_api/routes.py 的 QueryActor），source=all 时它们会被当成角色包
    # 画进趋势线，而那本来就不是角色。
    conds.append(AuditLog.role_code.in_(select(RolePack.code)))

    totals = (
        await session.execute(
            select(
                AuditLog.role_code,
                func.count().label("calls"),
                _ok_sum().label("ok_calls"),
                func.count(func.distinct(AuditLog.token_hash)).label("active_analysts"),
                func.avg(AuditLog.latency_ms).label("avg_latency_ms"),
            )
            .where(and_(*conds))
            .group_by(AuditLog.role_code)
            .order_by(func.count().desc())
        )
    ).all()

    # 角色包名称与授权用户数（授权 ≠ 活跃，两者并排才能看出"发了没人用"）。
    # 两张表都按 code 索引，省掉一层 id 中转。
    name_by_code: dict[str, str] = dict(
        (await session.execute(select(RolePack.code, RolePack.name))).all()
    )
    granted: dict[str, int] = dict(
        (
            await session.execute(
                select(RolePack.code, func.count())
                .join(TokenRolePack, TokenRolePack.role_pack_id == RolePack.id)
                .group_by(RolePack.code)
            )
        ).all()
    )

    ranking = [
        {
            "role_code": r.role_code,
            "role_name": name_by_code.get(r.role_code),
            "calls": int(r.calls or 0),
            "ok_calls": int(r.ok_calls or 0),
            "ok_rate": _rate(int(r.ok_calls or 0), int(r.calls or 0)),
            "active_analysts": int(r.active_analysts or 0),
            "authorized_analysts": granted.get(r.role_code, 0),
            "avg_latency_ms": _ms(r.avg_latency_ms),
        }
        for r in totals
    ]

    bucket = _bucket_expr(scope.granularity)
    raw = (
        await session.execute(
            select(
                bucket.label("bucket"),
                AuditLog.role_code,
                func.count().label("calls"),
                func.count(func.distinct(AuditLog.token_hash)).label("active_analysts"),
            )
            .where(and_(*conds))
            .group_by(bucket, AuditLog.role_code)
            .order_by(bucket)
        )
    ).all()
    keys = _bucket_keys(scope.start, scope.end, scope.granularity)
    lanes = [r["role_code"] for r in ranking]
    calls_grid: dict[str, dict[str, int]] = {k: {c: 0 for c in lanes} for k in keys}
    users_grid: dict[str, dict[str, int]] = {k: {c: 0 for c in lanes} for k in keys}
    for r in raw:
        k = _iso(r.bucket)
        if k in calls_grid and r.role_code in lanes:
            calls_grid[k][r.role_code] = int(r.calls or 0)
            users_grid[k][r.role_code] = int(r.active_analysts or 0)

    releases = (
        await session.execute(
            select(
                RolePack.code,
                RolePackVersion.version,
                RolePackVersion.released_at,
            )
            .join(RolePack, RolePack.id == RolePackVersion.role_pack_id)
            .where(RolePackVersion.released_at.isnot(None))
            .where(RolePackVersion.released_at >= db_to_utc(scope.start))
            .where(RolePackVersion.released_at < db_to_utc(scope.end))
            .order_by(RolePackVersion.released_at)
        )
    ).all()

    return {
        "ranking": ranking,
        "lanes": lanes,
        "calls_series": [{"bucket": k, **calls_grid[k]} for k in keys],
        "active_analysts_series": [{"bucket": k, **users_grid[k]} for k in keys],
        "has_data": {
            "ranking": bool(ranking),
            "calls_series": bool(lanes),
            "active_analysts_series": bool(lanes),
        },
        "releases": [
            {
                "role_code": code,
                "version": version,
                "released_at": utc_iso(released_at),
            }
            for code, version, released_at in releases
        ],
    }


async def users_stats(
    session: AsyncSession, scope: ClientScope
) -> dict[str, Any]:
    """活跃/新增用户趋势、用量排行、闲置 token、周留存。

    只统计客户端链路（对外数据应用没有"人"的概念，后台动作是运营自己）。
    """
    conds = scope.conds()
    bucket = _bucket_expr(scope.granularity)

    per_bucket = (
        await session.execute(
            select(
                bucket.label("bucket"),
                func.count(func.distinct(AuditLog.token_hash)).label("active_analysts"),
                func.count().label("calls"),
            )
            .where(and_(*conds))
            .group_by(bucket)
            .order_by(bucket)
        )
    ).all()

    # 每个 token_hash 在窗口内的用量；同时拿到"窗口内活跃用户集合"
    per_user = (
        await session.execute(
            select(
                AuditLog.token_hash,
                func.count().label("calls"),
                _ok_sum().label("ok_calls"),
                func.max(AuditLog.ts).label("last_ts"),
            )
            .where(and_(*conds))
            .group_by(AuditLog.token_hash)
            .order_by(func.count().desc())
        )
    ).all()

    # 新增分析师 = 首次通过网关鉴权落在此桶。读 tokens.first_used_at（鉴权时写死
    # 一次），而不是反查 MIN(audit_log.ts)——那条反查**没有时间下界**，是唯一一个
    # 180 天窗口守卫管不到的查询，还要把窗口内全部活跃 token 拼成巨型 IN 列表。
    # 现在是 tokens 小表上一次带索引的范围扫描，成本与审计表历史无关。
    #
    # 选了角色包时同样收窄，否则「新增」会算出全平台的数、在筛过的页面上超过
    # 「活跃」——旧实现是靠候选集取自 scope.conds() 顺带做到这一点的。这里按
    # **授权**收窄（token_role_packs），而不是"用该角色取过数"：新人常常是先被
    # 授权、当期还没用它取过数，按后者会把他们判成不存在。
    new_q = select(Token.first_used_at).where(
        Token.first_used_at >= scope.start,
        Token.first_used_at < scope.end,
    )
    if scope.role_code:
        new_q = new_q.where(
            Token.id.in_(
                select(TokenRolePack.token_id)
                .join(RolePack, RolePack.id == TokenRolePack.role_pack_id)
                .where(RolePack.code == scope.role_code)
            )
        )
    new_by_bucket: dict[str, int] = {}
    for (ts,) in (await session.execute(new_q)).all():
        key = _bucket_key_of(ts, scope.granularity)
        new_by_bucket[key] = new_by_bucket.get(key, 0) + 1

    by_key = {
        _iso(r.bucket): {
            "active_analysts": int(r.active_analysts or 0),
            "calls": int(r.calls or 0),
        }
        for r in per_bucket
    }
    # 补零走和 overview 同一个 fill_buckets，别让两条曲线的桶边界有机会分叉
    series = [
        {
            **row,
            "new_analysts": new_by_bucket.get(row["bucket"], 0),
            "calls_per_analyst": round(row["calls"] / row["active_analysts"], 1)
            if row["active_analysts"]
            else None,
        }
        for row in fill_buckets(
            by_key, scope.start, scope.end, scope.granularity, {"active_analysts": 0, "calls": 0}
        )
    ]

    top = await _top_users(session, per_user[:TOP_USERS_LIMIT])
    idle = await _idle_tokens(session)
    retention = await _weekly_retention(session, scope.end)
    return {
        "series": series,
        "top": top,
        "idle": idle,
        "retention": retention,
        # idle / retention 是固定窗口板块（30 天阈值 / 最近 4 周），不随所选
        # 时间窗变化——板块头会据 meta 标注这一点。
        "has_data": {
            "series": bool(by_key),
            "top": bool(top),
            "idle": bool(idle),
            "retention": bool(retention),
        },
    }


async def _top_users(
    session: AsyncSession, rows: list[Any]
) -> list[dict[str, Any]]:
    """把 token_hash 的用量排行翻译成人（user_label）并挂上绑定角色。

    ``first_used_at`` 顺着这次已有的 Token 查询一起取回——它此前来自一条独立的
    ``MIN(audit_log.ts)`` 反查（无时间下界，见 users_stats 的注释）。
    """
    if not rows:
        return []
    hashes = [r.token_hash for r in rows]
    tokens = (
        await session.execute(
            select(
                Token.id, Token.token_hash, Token.user_label, Token.first_used_at
            ).where(Token.token_hash.in_(hashes))
        )
    ).all()
    token_by_hash = {h: (tid, label, first) for tid, h, label, first in tokens}

    roles_by_token: dict[int, list[str]] = {}
    if tokens:
        for tid, code in (
            await session.execute(
                select(TokenRolePack.token_id, RolePack.code)
                .join(RolePack, RolePack.id == TokenRolePack.role_pack_id)
                .where(TokenRolePack.token_id.in_([t[0] for t in tokens]))
            )
        ).all():
            roles_by_token.setdefault(tid, []).append(code)

    out = []
    for r in rows:
        tid, label, first_used = token_by_hash.get(r.token_hash, (None, None, None))
        calls = int(r.calls or 0)
        out.append(
            {
                # 完整哈希用于下钻到审计中心的调用明细（审计页本来就展示它）
                "token_hash": r.token_hash,
                "token_hash_prefix": r.token_hash[:8] if r.token_hash else None,
                "user_label": label or "(已删除 token)",
                "calls": calls,
                "ok_rate": _rate(int(r.ok_calls or 0), calls),
                "last_active_at": r.last_ts.isoformat() if r.last_ts else None,
                "first_seen_at": first_used.isoformat() if first_used else None,
                "roles": sorted(roles_by_token.get(tid, [])) if tid else [],
            }
        )
    return out


async def _idle_tokens(session: AsyncSession) -> list[dict[str, Any]]:
    """长期无调用的在用 token。

    ``tokens.last_used_at`` 是 0032 之后才开始写的，历史 token 恒为 NULL；
    因此对**这些**行才回退到 ``MAX(audit_log.ts)``，让这张表在迁移当天就是准的，
    而不是把所有老用户误判成闲置。节流写入铺开后回退集会收敛到空。

    闲置判定下推到 SQL（``last_used_at IS NULL OR < cutoff``），一来 0032 建的
    ``ix_tokens_last_used_at`` 才有用武之地，二来后面这段循环只处理候选行。
    """
    now = now_db()
    cutoff = now - timedelta(days=IDLE_DAYS)
    rows = (
        await session.execute(
            select(
                Token.token_hash, Token.user_label, Token.expires_at,
                Token.last_used_at,
            )
            .where(Token.status == "active")
            .where(
                or_(Token.last_used_at.is_(None), Token.last_used_at < cutoff)
            )
        )
    ).all()
    if not rows:
        return []
    # 只有从没写过 last_used_at 的老 token 才需要扫审计兜底
    need_fallback = [r.token_hash for r in rows if r.last_used_at is None]
    last_audit: dict[str, datetime] = (
        dict(
            (
                await session.execute(
                    select(AuditLog.token_hash, func.max(AuditLog.ts))
                    .where(AuditLog.token_hash.in_(need_fallback))
                    .group_by(AuditLog.token_hash)
                )
            ).all()
        )
        if need_fallback
        else {}
    )

    out = []
    for r in rows:
        effective = r.last_used_at or last_audit.get(r.token_hash)
        if effective is not None and effective >= cutoff:
            continue
        out.append(
            {
                "user_label": r.user_label,
                "token_hash_prefix": r.token_hash[:8],
                "expires_at": r.expires_at.isoformat() if r.expires_at else None,
                "last_used_at": effective.isoformat() if effective else None,
                "idle_days": (now - effective).days if effective else None,
            }
        )
    # 从未用过的排最前，其余按闲置时长倒序
    out.sort(key=lambda x: (x["idle_days"] is not None, -(x["idle_days"] or 0)))
    return out


async def _weekly_retention(
    session: AsyncSession, end: datetime
) -> list[dict[str, Any]]:
    """近 4 周的周活与周留存（上周活跃且本周仍活跃的比例）。

    留存窗口独立于用户选择的时间窗——它固定看最近几周，否则"上周"没有数据。
    """
    span_start = end - timedelta(weeks=RETENTION_WEEKS + 1)
    # 周起点口径只有 _bucket_expr 一处，别在这里重写一遍
    week = _bucket_expr("week")
    rows = (
        await session.execute(
            select(week.label("bucket"), AuditLog.token_hash)
            .where(AuditLog.ts >= span_start, AuditLog.ts < end)
            .where(*sa_conds(CallSource.CLIENT))
            .group_by(week, AuditLog.token_hash)
        )
    ).all()
    sets: dict[str, set[str]] = {}
    for r in rows:
        sets.setdefault(_iso(r.bucket), set()).add(r.token_hash)

    keys = sorted(sets)[-RETENTION_WEEKS:]
    out = []
    for i, k in enumerate(keys):
        cur = sets[k]
        prev_key = keys[i - 1] if i else None
        prev = sets.get(prev_key, set()) if prev_key else set()
        out.append(
            {
                "week": k,
                "active_analysts": len(cur),
                "retained_users": len(cur & prev) if prev else None,
                "retention_rate": _rate(len(cur & prev), len(prev)) if prev else None,
            }
        )
    return out
