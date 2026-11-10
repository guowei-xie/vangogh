from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, require_perm
from vangogh.admin.routes._analytics_scope import ops_scope
from vangogh.admin.services import user_display
from vangogh.admin.services.analytics import OpsScope, ops_lens
from vangogh.common.audit_source import CallSource, classify
from vangogh.common.db import get_session
from vangogh.common.models import AuditLog, DataApp, RolePack, Token

router = APIRouter(prefix="/audit", tags=["audit"])

_AUDIT_READ = Depends(require_perm("audit.read"))
_SESSION = Depends(get_session)
_OPS = Depends(ops_scope)


@router.get("")
async def query_audit(
    token_hash: str | None = Query(default=None),
    role_pack_code: str | None = Query(default=None),
    table: str | None = Query(default=None),
    from_ts: datetime | None = Query(default=None, alias="from"),
    to_ts: datetime | None = Query(default=None, alias="to"),
    limit: int = Query(default=200, le=1000),
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = Depends(require_perm("audit.read")),
):
    conds = []
    if token_hash:
        conds.append(AuditLog.token_hash == token_hash)
    if role_pack_code:
        resolved_id = (
            await session.execute(
                select(RolePack.id).where(RolePack.code == role_pack_code)
            )
        ).scalar_one_or_none()
        # 未命中时返回空集，避免误把 id 过滤丢掉导致全量返回
        conds.append(AuditLog.role_pack_id == (resolved_id if resolved_id is not None else -1))
    if from_ts:
        conds.append(AuditLog.ts >= from_ts)
    if to_ts:
        conds.append(AuditLog.ts <= to_ts)
    stmt = select(AuditLog)
    if conds:
        stmt = stmt.where(and_(*conds))
    stmt = stmt.order_by(AuditLog.ts.desc()).limit(limit)
    rows = (await session.execute(stmt)).scalars().all()

    # 过滤 table 后再去做一次性反查，避免对非展示行做 IN 查询
    filtered = [r for r in rows if not table or (r.tables and table in r.tables)]

    token_hashes = {r.token_hash for r in filtered if r.token_hash}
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
    rp_by_id: dict[int, tuple[str, str]] = {}
    if role_pack_ids:
        rp_rows = (
            await session.execute(
                select(RolePack.id, RolePack.code, RolePack.name).where(
                    RolePack.id.in_(role_pack_ids)
                )
            )
        ).all()
        rp_by_id = {rid: (code, name) for rid, code, name in rp_rows}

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
    return out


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
