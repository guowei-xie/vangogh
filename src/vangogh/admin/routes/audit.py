from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, require_perm
from vangogh.admin.routes._analytics_scope import ops_scope
from vangogh.admin.services import user_display
from vangogh.admin.services.analytics import OpsScope, ops_lens
from vangogh.admin.services.analytics.consumption import template_code_expr
from vangogh.admin.services.analytics.metrics import _ok_sum, _slow_sum, slow_cond
from vangogh.admin.services.analytics.window import _to_naive_db
from vangogh.common.audit_source import CallSource, classify, sa_conds
from vangogh.common.db import get_session
from vangogh.common.models import AuditLog, DataApp, RolePack, Token

router = APIRouter(prefix="/audit", tags=["audit"])

_AUDIT_READ = Depends(require_perm("audit.read"))
_SESSION = Depends(get_session)
_OPS = Depends(ops_scope)


@dataclass(frozen=True)
class AuditFilter:
    """调用明细与汇总共用的筛选条件。

    两个接口必须吃同一套条件——汇总说「失败 12 次」、明细里却翻出 15 条，
    运营就不知道该信哪个。看板下钻过来的链接也只依赖这里的参数名。
    """

    token_hash: str | None = None
    role_code: str | None = None
    tool: str | None = None
    table: str | None = None
    ok: bool | None = None
    slow: bool = False
    source: CallSource = CallSource.ALL
    from_ts: datetime | None = None
    to_ts: datetime | None = None

    def conds(self) -> list[Any]:
        conds: list[Any] = []
        if self.token_hash:
            conds.append(AuditLog.token_hash == self.token_hash)
        if self.role_code:
            # 直接按 role_code 列匹配：元数据类工具只写 role_code、role_pack_id 为空，
            # 按 id 过滤会漏掉它们（看板的角色口径也是 role_code）。
            conds.append(AuditLog.role_code == self.role_code)
        if self.tool:
            conds.append(AuditLog.tool == self.tool)
        if self.table:
            # 放进 SQL 而不是取回后在内存里筛：否则分页和总数都会错
            conds.append(func.json_contains(AuditLog.tables, func.json_quote(self.table)))
        if self.ok is not None:
            conds.append(AuditLog.ok == (1 if self.ok else 0))
        if self.slow:
            conds.append(slow_cond())
        if self.from_ts:
            conds.append(AuditLog.ts >= self.from_ts)
        if self.to_ts:
            # 右开区间，与运营分析的时间窗（window.parse_window）一致，
            # 下钻过来的条数才能和看板上的数字对上
            conds.append(AuditLog.ts < self.to_ts)
        conds.extend(sa_conds(self.source))
        return conds


def audit_filter(
    token_hash: str | None = Query(default=None),
    role_code: str | None = Query(default=None),
    role_pack_code: str | None = Query(
        default=None, description="旧参数名，等同 role_code；请改用 role_code"
    ),
    tool: str | None = Query(default=None),
    table: str | None = Query(default=None),
    ok: bool | None = Query(default=None),
    slow: bool = Query(default=False),
    source: CallSource = Query(default=CallSource.ALL),
    from_ts: datetime | None = Query(default=None, alias="from"),
    to_ts: datetime | None = Query(default=None, alias="to"),
) -> AuditFilter:
    return AuditFilter(
        token_hash=token_hash or None,
        # 旧参数 role_pack_code 曾按 role_pack_id 匹配、会漏元数据类工具；现按同一列口径处理
        role_code=role_code or role_pack_code or None,
        tool=tool or None,
        table=table or None,
        ok=ok,
        slow=slow,
        source=source,
        from_ts=_to_naive_db(from_ts),
        to_ts=_to_naive_db(to_ts),
    )


_FILTER = Depends(audit_filter)


@router.get("")
async def query_audit(
    f: AuditFilter = _FILTER,
    limit: int = Query(default=50, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = _SESSION,
    _p: AdminPrincipal = _AUDIT_READ,
):
    conds = f.conds()
    total = (
        await session.execute(select(func.count()).select_from(AuditLog).where(*conds))
    ).scalar_one()
    stmt = (
        select(AuditLog)
        .where(*conds)
        .order_by(AuditLog.ts.desc(), AuditLog.id.desc())
        .offset(offset)
        .limit(limit)
    )
    filtered = (await session.execute(stmt)).scalars().all()

    token_hashes = {r.token_hash for r in filtered if r.token_hash}
    if f.token_hash:
        token_hashes.add(f.token_hash)
    label_by_hash: dict[str, str] = {}
    if token_hashes:
        token_rows = (
            await session.execute(
                select(Token.token_hash, Token.user_label).where(
                    Token.token_hash.in_(token_hashes)
                )
            )
        ).all()
        label_by_hash = {h: lbl for h, lbl in token_rows}

    role_pack_ids = {r.role_pack_id for r in filtered if r.role_pack_id}
    role_codes = {r.role_code for r in filtered if r.role_code}
    rp_by_id: dict[int, tuple[str, str]] = {}
    name_by_code: dict[str, str] = {}
    if role_pack_ids or role_codes:
        rp_rows = (
            await session.execute(
                select(RolePack.id, RolePack.code, RolePack.name).where(
                    or_(RolePack.id.in_(role_pack_ids), RolePack.code.in_(role_codes))
                )
            )
        ).all()
        rp_by_id = {rid: (code, name) for rid, code, name in rp_rows}
        name_by_code = {code: name for _, code, name in rp_rows}

    app_ids = {r.data_app_id for r in filtered if r.data_app_id}
    app_code_by_id: dict[int, str] = {}
    if app_ids:
        app_rows = (
            await session.execute(
                select(DataApp.id, DataApp.code).where(DataApp.id.in_(app_ids))
            )
        ).all()
        app_code_by_id = {aid: code for aid, code in app_rows}

    # 操作人存的是 username（可能是 lark_xxx 这种不可读的），与运营动作概览同一批数据，
    # 展示口径必须一致——那边显示真名这边显示 id，点的还是同一条记录。
    actor_names = await user_display.resolve_display_names(
        session, [(r.details or {}).get("actor") for r in filtered]
    )

    out = []
    for r in filtered:
        actor = (r.details or {}).get("actor") if r.details else None
        actor_label = user_display.label(actor, actor_names)
        # 分类口径的唯一真源在 common/audit_source；这里只负责把它翻译成展示标签
        source = classify(
            data_app_id=r.data_app_id,
            token_hash=r.token_hash,
            actor=actor,
            tool=r.tool,
        )
        if source is CallSource.DATA_APP:
            # 对外取数服务调用（token_hash 存的是 key_hash，不查 Token 表）
            submitter_label = app_code_by_id.get(r.data_app_id) or f"(应用 #{r.data_app_id})"
            if actor:
                # 后台试跑：data_app_id + details.actor 双非空
                submitter_label = f"{actor_label} → {submitter_label}"
        elif source is CallSource.CLIENT:
            submitter_label = label_by_hash.get(r.token_hash) or "(未知 token)"
        elif source is CallSource.ADMIN:
            submitter_label = actor_label or user_display.UNRECORDED
        else:
            submitter_label = "-"
        rp_code, rp_name = rp_by_id.get(r.role_pack_id or 0, (None, None))
        if rp_code is None and r.role_code:
            # 元数据类工具只有 role_code；对外链路是 app:<code>，查不到名字就只显示 code
            rp_code, rp_name = r.role_code, name_by_code.get(r.role_code)
        out.append(
            {
                "id": r.id,
                "token_hash": r.token_hash,
                "token_hash_prefix": (r.token_hash[:8] if r.token_hash else None),
                "submitter_label": submitter_label,
                "submitter_source": source.value,
                "role_pack_id": r.role_pack_id,
                "role_pack_code": rp_code,
                "role_pack_name": rp_name,
                "tool": r.tool,
                "tables": r.tables,
                "ok": bool(r.ok),
                "err_code": r.err_code,
                "latency_ms": r.latency_ms,
                "rows_returned": r.rows_returned,
                "details": r.details,
                "ts": r.ts,
            }
        )
    return {
        "items": out,
        "total": int(total or 0),
        # 筛选里的分析师要显示成人名：本页可能一行都没有（翻页越界、全被筛掉）
        "token_label": label_by_hash.get(f.token_hash) if f.token_hash else None,
    }


#: 汇总里「常用表」靠取回 tables 列在内存里计数（避免 JSON_TABLE 方言）；
#: 只看最近这么多行，超过时响应里标 tables_sampled。
DIGEST_TABLE_SAMPLE = 5000
DIGEST_TOP_N = 8


def count_tables(rows: list[list[str] | None], top_n: int = DIGEST_TOP_N) -> list[dict[str, Any]]:
    counter: Counter[str] = Counter()
    for tables in rows:
        # 一次调用里同一张表出现两次（自连接）只算一次
        counter.update(set(tables or []))
    return [{"key": k, "calls": n} for k, n in counter.most_common(top_n)]


@router.get("/digest")
async def audit_digest(
    f: AuditFilter = _FILTER,
    session: AsyncSession = _SESSION,
    _p: AdminPrincipal = _AUDIT_READ,
):
    """调用明细顶部的汇总：这批调用主要在干什么。

    与 ``GET /audit`` 吃同一套筛选（:class:`AuditFilter`），数字才能和下方明细对上。
    """
    conds = f.conds()
    totals = (
        await session.execute(
            select(
                func.count().label("calls"),
                _ok_sum().label("ok_calls"),
                _slow_sum().label("slow_calls"),
                # 只数客户端来源的 token：对外应用行的 token_hash 存的是应用 key 的哈希，
                # 混进来会和看板的「活跃分析师」对不上
                func.count(
                    func.distinct(
                        case((and_(*sa_conds(CallSource.CLIENT)), AuditLog.token_hash))
                    )
                ).label("users"),
                func.min(AuditLog.ts).label("first_ts"),
                func.max(AuditLog.ts).label("last_ts"),
            ).where(*conds)
        )
    ).one()
    calls = int(totals.calls or 0)

    async def top_by(col: Any, *extra: Any) -> list[dict[str, Any]]:
        rows = (
            await session.execute(
                select(col.label("key"), func.count().label("calls"))
                .where(*conds, col.isnot(None), *extra)
                .group_by(col)
                .order_by(func.count().desc())
                .limit(DIGEST_TOP_N)
            )
        ).all()
        return [{"key": r.key, "calls": int(r.calls)} for r in rows]

    table_rows = (
        await session.execute(
            select(AuditLog.tables)
            .where(*conds, AuditLog.tables.isnot(None))
            .order_by(AuditLog.ts.desc())
            # 多取一行：恰好 DIGEST_TABLE_SAMPLE 行时不算抽样
            .limit(DIGEST_TABLE_SAMPLE + 1)
        )
    ).scalars().all()
    tables_sampled = len(table_rows) > DIGEST_TABLE_SAMPLE

    return {
        "calls": calls,
        "ok_calls": int(totals.ok_calls or 0),
        "slow_calls": int(totals.slow_calls or 0),
        "users": int(totals.users or 0),
        "first_ts": totals.first_ts,
        "last_ts": totals.last_ts,
        "by_tool": await top_by(AuditLog.tool),
        "by_role": await top_by(AuditLog.role_code),
        "by_err": await top_by(AuditLog.err_code, AuditLog.ok == 0),
        "by_template": await top_by(template_code_expr()),
        "by_table": count_tables(list(table_rows[:DIGEST_TABLE_SAMPLE])),
        "tables_sampled": tables_sampled,
    }


@router.get("/summary")
async def audit_summary(
    scope: OpsScope = _OPS,
    session: AsyncSession = _SESSION,
    _p: AdminPrincipal = _AUDIT_READ,
):
    """后台运营动作概览。

    这块以前挂在运营分析的「来源 = 后台运营动作」下，但它不是用量分析：
    plugin_build 的次数不表达任何资源消耗，实体是运营账号而不是被服务的对象。
    放在审计中心才对得上——审计中心本来就按行展示"谁做了什么"。

    权限是 ``audit.read`` 而非 ``analytics.read``：只做反馈的运营不该因为想看
    自己的操作记录而被要求分析权限。
    """
    return await ops_lens.summary(session, scope)
