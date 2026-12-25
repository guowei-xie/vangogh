"""数据应用（对外 SQL 取数服务）业务逻辑。

应用 CRUD、API key 签发/吊销、ACL 与模板白名单全量替换、审计/用量统计、
以某应用身份试跑。试跑直接调 gateway/query_service 共享管道（admin 进程与
gateway 共享代码库与两个库，且已有 introspect 直连业务库的先例），
不转发 gateway HTTP——key 明文不落库，转发无法以应用身份鉴权。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.schemas import (
    CreateDataAppKeyReq,
    CreateDataAppReq,
    DataAppDryRunReq,
    DataAppPatchReq,
    TableAclEntry,
)
from vangogh.admin.services.role_pack_svc import raise_if_tables_archived
from vangogh.common.auth import generate_token, hash_token
from vangogh.common.errors import VangoghError
from vangogh.common.models import (
    AuditLog,
    DataApp,
    DataAppApiKey,
    DataAppTableAcl,
    DataAppTemplate,
    SqlTemplate,
)
from vangogh.common.timebase import now_utc as _now
from vangogh.common.timebase import utc_iso
from vangogh.gateway.acl import load_app_acl, resolve_app_template
from vangogh.gateway.audit import truncate_params
from vangogh.gateway.query_service import (
    QueryActor,
    render_template_row,
    run_guarded_select,
)

_KEY_PREFIX = "dak_"


async def _get_app(session: AsyncSession, app_id: int) -> DataApp:
    app = (
        await session.execute(select(DataApp).where(DataApp.id == app_id))
    ).scalar_one_or_none()
    if app is None:
        raise VangoghError("DATA_APP_NOT_FOUND", "数据应用不存在", 404)
    return app


async def create_app(
    session: AsyncSession, req: CreateDataAppReq, created_by: str
) -> dict[str, Any]:
    dup = (
        await session.execute(select(DataApp.id).where(DataApp.code == req.code))
    ).scalar_one_or_none()
    if dup is not None:
        raise VangoghError("DATA_APP_CODE_EXISTS", f"code={req.code} 已存在", 400)
    app = DataApp(
        code=req.code,
        name=req.name,
        description=req.description,
        allow_free_sql=req.allow_free_sql,
        rate_per_second=req.rate_per_second,
        rate_per_minute=req.rate_per_minute,
        created_by=created_by,
        status="active",
    )
    session.add(app)
    await session.commit()
    await session.refresh(app)
    return {"id": app.id, "code": app.code}


async def update_app(
    session: AsyncSession, app_id: int, req: DataAppPatchReq
) -> dict[str, Any]:
    app = await _get_app(session, app_id)
    if req.name is not None:
        app.name = req.name
    if req.description is not None:
        app.description = req.description
    if req.status is not None:
        app.status = req.status
    if req.allow_free_sql is not None:
        app.allow_free_sql = req.allow_free_sql
    if req.clear_rate_limit:
        app.rate_per_second = None
        app.rate_per_minute = None
    else:
        if req.rate_per_second is not None:
            app.rate_per_second = req.rate_per_second
        if req.rate_per_minute is not None:
            app.rate_per_minute = req.rate_per_minute
    await session.commit()
    return {"id": app.id, "code": app.code, "status": app.status}


async def list_apps(
    session: AsyncSession, status: str | None = None
) -> list[dict[str, Any]]:
    stmt = select(DataApp).order_by(DataApp.code)
    if status:
        stmt = stmt.where(DataApp.status == status)
    else:
        stmt = stmt.where(DataApp.status != "archived")
    apps = (await session.execute(stmt)).scalars().all()
    if not apps:
        return []
    app_ids = [a.id for a in apps]
    key_counts = dict(
        (
            await session.execute(
                select(DataAppApiKey.app_id, func.count())
                .where(DataAppApiKey.app_id.in_(app_ids))
                .where(DataAppApiKey.status == "active")
                .group_by(DataAppApiKey.app_id)
            )
        ).all()
    )
    last_calls = dict(
        (
            await session.execute(
                select(AuditLog.data_app_id, func.max(AuditLog.ts))
                .where(AuditLog.data_app_id.in_(app_ids))
                .group_by(AuditLog.data_app_id)
            )
        ).all()
    )
    return [
        {
            "id": a.id,
            "code": a.code,
            "name": a.name,
            "status": a.status,
            "allow_free_sql": a.allow_free_sql,
            "active_key_count": key_counts.get(a.id, 0),
            "last_called_at": last_calls.get(a.id),
            "created_at": a.created_at,
        }
        for a in apps
    ]


async def get_app_detail(session: AsyncSession, app_id: int) -> dict[str, Any]:
    app = await _get_app(session, app_id)
    keys = (
        await session.execute(
            select(DataAppApiKey)
            .where(DataAppApiKey.app_id == app_id)
            .order_by(DataAppApiKey.created_at.desc())
        )
    ).scalars().all()
    acl_rows = (
        await session.execute(
            select(DataAppTableAcl)
            .where(DataAppTableAcl.app_id == app_id)
            .order_by(DataAppTableAcl.table_name)
        )
    ).scalars().all()
    tpl_rows = (
        await session.execute(
            select(DataAppTemplate.template_code)
            .where(DataAppTemplate.app_id == app_id)
            .order_by(DataAppTemplate.template_code)
        )
    ).scalars().all()
    return {
        "id": app.id,
        "code": app.code,
        "name": app.name,
        "description": app.description,
        "status": app.status,
        "allow_free_sql": app.allow_free_sql,
        "rate_per_second": app.rate_per_second,
        "rate_per_minute": app.rate_per_minute,
        "created_by": app.created_by,
        "created_at": app.created_at,
        "updated_at": app.updated_at,
        "keys": [
            {
                "id": k.id,
                "key_prefix": k.key_prefix,
                "name": k.name,
                "status": k.status,
                "expires_at": utc_iso(k.expires_at),
                "last_used_at": k.last_used_at,
                "created_at": k.created_at,
                "revoked_at": utc_iso(k.revoked_at),
            }
            for k in keys
        ],
        "acl": [
            {
                "table_name": r.table_name,
                "allowed_columns": r.allowed_columns,
                "row_filter_sql": r.row_filter_sql,
            }
            for r in acl_rows
        ],
        "template_codes": list(tpl_rows),
    }


# ---------------- API keys ----------------

async def issue_key(
    session: AsyncSession, app_id: int, req: CreateDataAppKeyReq
) -> dict[str, Any]:
    """签发 key；明文只在本次响应返回，库中仅存 SHA256。"""
    await _get_app(session, app_id)
    raw = _KEY_PREFIX + generate_token()
    expires_at = (
        _now() + timedelta(days=req.expires_in_days)
        if req.expires_in_days is not None
        else None
    )
    row = DataAppApiKey(
        app_id=app_id,
        key_hash=hash_token(raw),
        key_prefix=raw[:12],
        name=req.name,
        status="active",
        expires_at=expires_at,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return {
        "api_key": raw,
        "key_id": row.id,
        "key_prefix": row.key_prefix,
        "expires_at": row.expires_at,
    }


async def revoke_key(session: AsyncSession, app_id: int, key_id: int) -> dict[str, Any]:
    row = (
        await session.execute(
            select(DataAppApiKey)
            .where(DataAppApiKey.id == key_id)
            .where(DataAppApiKey.app_id == app_id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise VangoghError("DATA_APP_KEY_NOT_FOUND", "API key 不存在", 404)
    row.status = "revoked"
    row.revoked_at = _now()
    await session.commit()
    return {"key_id": row.id, "key_prefix": row.key_prefix}


# ---------------- ACL / 模板白名单 ----------------

async def replace_acl(
    session: AsyncSession, app_id: int, entries: list[TableAclEntry]
) -> dict[str, int]:
    """全量替换应用 ACL（PUT 语义）。表无需保留的行级状态，删全重建即等价。"""
    await _get_app(session, app_id)
    await raise_if_tables_archived(session, [e.table_name for e in entries])
    await session.execute(
        delete(DataAppTableAcl).where(DataAppTableAcl.app_id == app_id)
    )
    session.add_all(
        DataAppTableAcl(
            app_id=app_id,
            table_name=e.table_name,
            allowed_columns=e.allowed_columns,
            row_filter_sql=e.row_filter_sql,
        )
        for e in entries
    )
    await session.commit()
    return {"count": len(entries)}


async def replace_templates(
    session: AsyncSession, app_id: int, template_codes: list[str]
) -> dict[str, int]:
    """全量替换模板白名单；code 必须存在于 SqlTemplate 资产。"""
    await _get_app(session, app_id)
    codes = list(dict.fromkeys(template_codes))
    if codes:
        found = set(
            (
                await session.execute(
                    select(SqlTemplate.code).where(SqlTemplate.code.in_(codes))
                )
            ).scalars().all()
        )
        missing = sorted(set(codes) - found)
        if missing:
            raise VangoghError(
                "TEMPLATE_NOT_FOUND", f"SQL 模板不存在: {missing}", 404, {"missing": missing}
            )
    await session.execute(
        delete(DataAppTemplate).where(DataAppTemplate.app_id == app_id)
    )
    session.add_all(
        DataAppTemplate(app_id=app_id, template_code=c) for c in codes
    )
    await session.commit()
    return {"count": len(codes)}


# ---------------- 调用明细 ----------------
#
# 日聚合曾经也在这里（aggregate_stats）：不补零、没有时间窗守卫、指标比看板少，
# 于是同一个应用在详情页和看板能看到对不上的数字。现在统一走
# services/analytics/data_app_lens —— 单应用与跨应用横比共用同一份聚合。
# 明细留在这里：排障是应用详情的本职。

async def query_audit(
    session: AsyncSession,
    app_id: int,
    *,
    from_ts: datetime | None = None,
    to_ts: datetime | None = None,
    ok: bool | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    await _get_app(session, app_id)
    stmt = select(AuditLog).where(AuditLog.data_app_id == app_id)
    if from_ts:
        stmt = stmt.where(AuditLog.ts >= from_ts)
    if to_ts:
        stmt = stmt.where(AuditLog.ts <= to_ts)
    if ok is not None:
        stmt = stmt.where(AuditLog.ok == (1 if ok else 0))
    stmt = stmt.order_by(AuditLog.ts.desc()).limit(limit)
    rows = (await session.execute(stmt)).scalars().all()
    return [
        {
            "id": r.id,
            "tool": r.tool,
            "tables": r.tables,
            "ok": bool(r.ok),
            "err_code": r.err_code,
            "latency_ms": r.latency_ms,
            "rows_returned": r.rows_returned,
            "details": _without_sql(r.details),
            "ts": r.ts,
        }
        for r in rows
    ]


def _without_sql(details: dict[str, Any] | None) -> dict[str, Any] | None:
    """去掉 SQL 原文：这个接口只要 data_apps.read，SQL 原文（含 WHERE 里的手机号、
    ID 等字面值）只给有 audit.read 的人在审计中心看。"""
    if not details:
        return details
    return {k: v for k, v in details.items() if k not in ("sql", "sql_truncated")}


# ---------------- 试跑 ----------------

async def dry_run(
    session: AsyncSession, app_id: int, req: DataAppDryRunReq, actor: str
) -> dict[str, Any]:
    """以指定应用身份试跑模板或自由 SQL。

    与线上链路走同一 resolve_app_template + run_guarded_select 管道
    （同等白名单/校验/ACL/脱敏），差异：
    - 不占应用限流额度
    - 自由 SQL 不受 allow_free_sql 限制（运营需要在开关打开前验证）
    - 审计 tool=admin.data_app.dry_run，details.actor 记运营账号
    """
    app = await _get_app(session, app_id)
    # ACL 必须在渲染之前加载：模板渲染要用它派生标识符（列名）白名单。
    # 这里原先是先渲染后加载 ACL，与另两条链路的时序相反。
    acl = await load_app_acl(session, app.id, app.code)

    if req.mode == "template":
        if not req.template_code:
            raise VangoghError("BAD_REQUEST", "mode=template 时 template_code 必填", 400)
        tpl = await resolve_app_template(session, app_id, req.template_code)
        sql = await render_template_row(session, acl, tpl, req.params)
    else:
        if not req.sql or not req.sql.strip():
            raise VangoghError("BAD_REQUEST", "mode=sql 时 sql 必填", 400)
        sql = req.sql

    return await run_guarded_select(
        session,
        QueryActor(data_app_id=app.id, role_code=acl.role_code),
        acl,
        sql,
        "admin.data_app.dry_run",
        audit_details={
            "actor": actor,
            "app_code": app.code,
            "mode": req.mode,
            # 渲染层是注入面，试跑恰好是运营自己手动喂参数的地方——审计缺入参最亏。
            # 另两条链路一开始就记了，这里此前漏了。
            "params": truncate_params(req.params),
        },
    )


async def list_live_apps_using_table(session: AsyncSession, table_name: str) -> list[dict[str, str]]:
    """未归档的数据应用里授权了这张表的（停用的应用恢复后仍会用到，一并算）。"""
    rows = (
        await session.execute(
            select(DataApp.code, DataApp.name)
            .join(DataAppTableAcl, DataAppTableAcl.app_id == DataApp.id)
            .where(DataAppTableAcl.table_name == table_name, DataApp.status != "archived")
        )
    ).all()
    return [{"code": c, "name": n} for c, n in rows]
