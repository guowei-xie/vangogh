"""MCP 工具的业务实现。PRD §9.1。"""
from __future__ import annotations

from typing import Any

from pydantic import AliasChoices, BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.services import change_proposal_svc, feedback_material_svc
from vangogh.common import lark_notify
from vangogh.common.asset_validation import validate_asset_payload
from vangogh.common.auth import TokenCtx, resolve_role
from vangogh.common.config import get_config
from vangogh.common.errors import VangoghError, TemplateNotFound
from vangogh.common.hashing import sha256_hex
from vangogh.common.models import (
    Feedback,
    RolePack,
    SqlTemplate,
    SystemAgent,
    UserPreference,
    UserPreferenceRevision,
)
from vangogh.common.sql_guard import RoleACL
from vangogh.gateway.acl import load_role_acl
from vangogh.gateway.audit import truncate_params, write_audit
from vangogh.gateway.business_db import execute_select
from vangogh.gateway.query_service import (
    QueryActor,
    describe_table_for_acl,
    list_tables_for_acl,
    load_tables_meta,
    render_template_row,
    run_guarded_select,
)
from vangogh.gateway.registry import ToolDef
from vangogh.gateway.role_pack import fetch_manifest_for, list_user_role_packs


class ListRolePacksReq(BaseModel):
    pass


class GetRolePackReq(BaseModel):
    role_code: str
    local_version: str | None = None


class RoleScopedReq(BaseModel):
    role_code: str


class DescribeTableReq(RoleScopedReq):
    # 同时接受 `table` 与 `table_name`：与角色包 ACL JSON 字段名（table_name）对齐，
    # 避免调用方根据 list_tables / get_role_pack 的输出直接构造请求时被字段名差异绊倒。
    table: str = Field(validation_alias=AliasChoices("table", "table_name"))


class RunTemplateReq(RoleScopedReq):
    template_id: str
    params: dict[str, Any] = Field(default_factory=dict)


class RunQueryReq(RoleScopedReq):
    sql: str


class SubmitFeedbackReq(RoleScopedReq):
    batch_id: str
    source_session_hash: str | None = None
    # 批次级上下文：data-collector 强制生成；后端二次校验，留 None 兜底防 Pydantic 抛 422
    session_scenario: str | None = None
    expected_outcome: str | None = None
    candidates: list[dict[str, Any]] = Field(default_factory=list)


class GetSystemAgentReq(BaseModel):
    name: str
    local_checksum: str | None = None


class ListPendingChangeProposalsReq(BaseModel):
    target_kind: str | None = None
    limit: int = Field(default=20, ge=1, le=20)


class GetChangeProposalReq(BaseModel):
    proposal_id: int


class SubmitChangeProposalRevisionReq(BaseModel):
    proposal_id: int
    payload: dict[str, Any]
    agent_label: str
    model_name: str | None = None
    rationale: str | None = None


class ListFeedbackMaterialsReq(BaseModel):
    target_kind: str | None = None
    status: str | None = None
    limit: int = Field(default=20, ge=1, le=20)


class GetFeedbackMaterialReq(BaseModel):
    material_id: int


class ProposeFromFeedbackMaterialReq(BaseModel):
    material_id: int
    target_kind: str
    target_code: str
    kind: str
    payload: dict[str, Any]
    agent_label: str
    model_name: str | None = None
    rationale: str | None = None


class ArchiveFeedbackMaterialReq(BaseModel):
    material_id: int
    actor: str
    reason: str | None = None


# source_client 仅作埋点，不参与合并语义判定。
_PREF_SOURCE_CLIENTS = ("claude", "codex", "cursor", "admin", "unknown")
_PREF_MAX_BYTES = 20 * 1024
_PREF_REVISIONS_KEEP = 20


def _normalize_source_client(value: str | None) -> str:
    if value in _PREF_SOURCE_CLIENTS:
        return value  # type: ignore[return-value]
    return "unknown"


class GetPreferenceReq(BaseModel):
    local_version: int | None = None


class PutPreferenceReq(BaseModel):
    content: str
    base_version: int
    source_client: str | None = None


class SetPreferenceSyncReq(BaseModel):
    enabled: bool
    source_client: str | None = None


# ----------------------------- 工具实现 -----------------------------

async def list_role_packs(
    session: AsyncSession, ctx: TokenCtx, _: ListRolePacksReq
) -> list[dict[str, str]]:
    return await list_user_role_packs(session, ctx.role_pack_ids)


async def get_role_pack(
    session: AsyncSession, ctx: TokenCtx, req: GetRolePackReq
) -> dict[str, Any]:
    role = await resolve_role(session, ctx, req.role_code)
    manifest, version, checksum = await fetch_manifest_for(session, ctx, role)
    if req.local_version and req.local_version == version:
        return {"status": "not_modified", "version": version, "checksum": checksum}
    return manifest


async def list_tables(
    session: AsyncSession, ctx: TokenCtx, req: RoleScopedReq
) -> list[dict[str, Any]]:
    """列出当前角色 ACL 内的所有业务表元数据；投影实现见 query_service。"""
    role = await resolve_role(session, ctx, req.role_code)
    acl = await load_role_acl(session, role)
    return await list_tables_for_acl(session, acl)


async def check_role_reachability(
    session: AsyncSession, ctx: TokenCtx, req: RoleScopedReq
) -> dict[str, Any]:
    """对当前角色 ACL 内所有表跑 LIMIT 0 探针，返回可达性快照。

    设计动机：调用方（典型场景：/vangogh:ask 的 READY 块）需要在第一次取数前就
    知道"元数据登记但底层不可达"的表清单，避免按预设 SQL 调用后才发现塌方。

    探针选择 ``SELECT 1 FROM <table> LIMIT 0``，DuckDB 会在优化阶段跳过实际扫描，
    只走 catalog 解析；命中 BACKEND_TABLE_MISSING / BACKEND_COLUMN_MISSING /
    BACKEND_SQL_ERROR / BUSINESS_DB_UNAVAILABLE 等错误码会被原样收集，调用方
    可直接读取 hint 字段做下一步处置。

    返回的 ``tables_unreachable`` 复用了顶层 BACKEND_* 错误的 details 字段，
    不另起一套 schema，避免调用方维护两份错误码翻译表。
    """
    from datetime import datetime, timezone

    role = await resolve_role(session, ctx, req.role_code)
    acl = await load_role_acl(session, role)
    meta_rows = await load_tables_meta(session, acl.allowed_tables.keys())
    tables_ok: list[str] = []
    tables_unreachable: list[dict[str, Any]] = []

    # 串行探针：DuckDB 一个 worker 串行也只需 ~50ms/表，4-8 张表足够快；
    # 并发反而要面对线程池调度与连接池占用，先串行求稳。
    for table in sorted(acl.allowed_tables.keys()):
        # 远程数据源的表不打本地 DuckDB（那只会误报 BACKEND_TABLE_MISSING），
        # 也不发远端请求（探活跑在每次会话启动，会烧掉远端限流配额）——
        # 只校验 config 段可用；真实故障留给查询时的可枚举错误码兜住。
        mr = meta_rows.get(table)
        if mr is not None and not mr.enabled:
            tables_unreachable.append({
                "table": table,
                "code": "TABLE_ARCHIVED",
                "hint": f"表 {table} 已下线，请从角色包授权中移除",
            })
            continue
        if mr is not None and mr.source_code:
            cfg = get_config().data_sources.get(mr.source_code)
            if cfg is not None and cfg.enabled and cfg.base_url:
                tables_ok.append(table)
            else:
                tables_unreachable.append({
                    "table": table,
                    "code": "DATA_SOURCE_UNAVAILABLE",
                    "hint": f"远程数据源 {mr.source_code} 未配置或未启用"
                    f"（config.ini [data_source.{mr.source_code}]）",
                })
            continue
        # ACL 表名已是注册键，由 load_role_acl 给出，无外部输入，f-string 安全。
        probe_sql = f"SELECT 1 FROM {table} LIMIT 0"
        try:
            await execute_select(probe_sql)
            tables_ok.append(table)
        except VangoghError as e:
            entry: dict[str, Any] = {"table": table, "code": e.code}
            for k in ("hint", "fix_command", "engine_message_excerpt"):
                v = (e.details or {}).get(k)
                if v:
                    entry[k] = v
            tables_unreachable.append(entry)

    return {
        "role_code": req.role_code,
        "checked_at": datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        "tables_ok": tables_ok,
        "tables_unreachable": tables_unreachable,
    }


async def describe_table(
    session: AsyncSession, ctx: TokenCtx, req: DescribeTableReq
) -> dict[str, Any]:
    role = await resolve_role(session, ctx, req.role_code)
    acl = await load_role_acl(session, role)
    return await describe_table_for_acl(session, acl, req.table)


async def _run_validated_sql(
    session: AsyncSession,
    ctx: TokenCtx,
    role: RolePack,
    acl: RoleACL,
    raw_sql: str,
    tool_name: str,
    *,
    audit_details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """MCP 链路薄封装；完整管道见 gateway/query_service.run_guarded_select。"""
    actor = QueryActor(
        token_hash=ctx.token_hash, role_pack_id=role.id, role_code=role.code
    )
    return await run_guarded_select(
        session, actor, acl, raw_sql, tool_name, audit_details=audit_details
    )


async def run_template_sql(
    session: AsyncSession, ctx: TokenCtx, req: RunTemplateReq
) -> dict[str, Any]:
    role = await resolve_role(session, ctx, req.role_code)
    acl = await load_role_acl(session, role)
    manifest, _, _ = await fetch_manifest_for(session, ctx, role)
    allowed_template_ids = {
        item.get("id") for item in manifest.get("sql_templates", []) if item.get("id")
    }
    if req.template_id not in allowed_template_ids:
        raise VangoghError(
            "TEMPLATE_NOT_IN_ROLE",
            f"模板 {req.template_id} 未配置到角色包 {role.code}",
            403,
        )
    # 角色包负责暴露可用模板；实际执行时仍要求资产 enabled。
    row = (
        await session.execute(
            select(SqlTemplate)
            .where(SqlTemplate.code == req.template_id)
            .where(SqlTemplate.enabled.is_(True))
        )
    ).scalars().first()
    if row is None:
        raise TemplateNotFound(req.template_id)
    sql = await render_template_row(session, acl, row, req.params)
    # 记下模板 code：审计只存 SQL 哈希，不记这一项就无法统计「哪些模板被用得最多」。
    # 一并记 params：渲染层是注入面，出事时要能从审计日志复原一次调用的入参。
    return await _run_validated_sql(
        session,
        ctx,
        role,
        acl,
        sql,
        "run_template_sql",
        audit_details={
            "template_code": req.template_id,
            "params": truncate_params(req.params),
        },
    )


async def run_query(
    session: AsyncSession, ctx: TokenCtx, req: RunQueryReq
) -> dict[str, Any]:
    role = await resolve_role(session, ctx, req.role_code)
    acl = await load_role_acl(session, role)
    return await _run_validated_sql(session, ctx, role, acl, req.sql, "run_query")


# 反馈白名单：内容资产沉淀 4 类 + 基建故障 1 类
# - 资产类（metric/sql_template/method/table_doc）：进角色包内容沉淀池，运营审核后并入 manifest
# - infra_bug：进维护方工单池，不影响角色包内容；候选体允许携带 trace_id/failing_table 等可观测字段
_FEEDBACK_CONTENT_CATEGORIES = {"metric", "sql_template", "method", "table_doc"}
_FEEDBACK_INFRA_CATEGORIES = {"infra_bug"}
_FEEDBACK_CATEGORIES = _FEEDBACK_CONTENT_CATEGORIES | _FEEDBACK_INFRA_CATEGORIES
_FEEDBACK_REQUIRED_FIELDS = ("id", "category", "summary", "diff_or_new")
_FEEDBACK_MAX_CANDIDATES = 5
_SESSION_SCENARIO_MAX_LEN = 2000
_EXPECTED_OUTCOME_MAX_LEN = 1000


def _validate_session_context(req: SubmitFeedbackReq) -> tuple[str, str]:
    """校验并返回 (session_scenario, expected_outcome) 的 trim 结果。"""
    scenario = (req.session_scenario or "").strip()
    if not scenario:
        raise VangoghError(
            "FEEDBACK_MISSING_SCENARIO",
            "session_scenario 必填：请生成本轮会话的需求/问题/现状摘要",
            422,
        )
    if len(scenario) > _SESSION_SCENARIO_MAX_LEN:
        raise VangoghError(
            "FEEDBACK_SCENARIO_TOO_LONG",
            f"session_scenario 长度 {len(scenario)} 超过上限 {_SESSION_SCENARIO_MAX_LEN}",
            422,
            {"max": _SESSION_SCENARIO_MAX_LEN, "got": len(scenario)},
        )
    outcome = (req.expected_outcome or "").strip()
    if not outcome:
        raise VangoghError(
            "FEEDBACK_MISSING_OUTCOME",
            "expected_outcome 必填：请生成期望效果与可验证的验收条件",
            422,
        )
    if len(outcome) > _EXPECTED_OUTCOME_MAX_LEN:
        raise VangoghError(
            "FEEDBACK_OUTCOME_TOO_LONG",
            f"expected_outcome 长度 {len(outcome)} 超过上限 {_EXPECTED_OUTCOME_MAX_LEN}",
            422,
            {"max": _EXPECTED_OUTCOME_MAX_LEN, "got": len(outcome)},
        )
    return scenario, outcome


def _validate_feedback_candidates(candidates: list[dict[str, Any]]) -> None:
    if not candidates:
        raise VangoghError("FEEDBACK_EMPTY", "candidates 不能为空", 422)
    if len(candidates) > _FEEDBACK_MAX_CANDIDATES:
        raise VangoghError(
            "FEEDBACK_TOO_MANY",
            f"单次最多 {_FEEDBACK_MAX_CANDIDATES} 条候选；当前 {len(candidates)} 条",
            422,
            {"max": _FEEDBACK_MAX_CANDIDATES, "got": len(candidates)},
        )
    seen_ids: set[str] = set()
    for idx, c in enumerate(candidates):
        if not isinstance(c, dict):
            raise VangoghError("FEEDBACK_BAD_SHAPE", f"candidate[{idx}] 非对象", 422)
        missing = [f for f in _FEEDBACK_REQUIRED_FIELDS if not c.get(f)]
        if missing:
            raise VangoghError(
                "FEEDBACK_MISSING_FIELD",
                f"candidate[{idx}] 缺字段: {','.join(missing)}",
                422,
                {"index": idx, "missing": missing},
            )
        cat = c["category"]
        if cat == "preference":
            raise VangoghError(
                "FEEDBACK_PREFERENCE_LEAKED",
                f"candidate[{idx}] preference 类禁止上报，应仅 append 本地 preferences.md",
                422,
                {"index": idx},
            )
        if cat not in _FEEDBACK_CATEGORIES:
            raise VangoghError(
                "FEEDBACK_BAD_CATEGORY",
                f"candidate[{idx}].category={cat!r} 不在白名单 {sorted(_FEEDBACK_CATEGORIES)}",
                422,
                {"index": idx, "allowed": sorted(_FEEDBACK_CATEGORIES)},
            )
        target_kind = c.get("target_kind") or cat
        if target_kind != cat:
            raise VangoghError(
                "FEEDBACK_BAD_TARGET_KIND",
                f"candidate[{idx}].target_kind 必须与 category 一致",
                422,
                {"index": idx, "category": cat, "target_kind": c.get("target_kind")},
            )
        if cat in {"sql_template", "method"} and c.get("asset_payload") is not None:
            asset_payload = c.get("asset_payload")
            if not isinstance(asset_payload, dict):
                raise VangoghError(
                    "FEEDBACK_MISSING_ASSET_PAYLOAD",
                    f"candidate[{idx}] 缺少结构化 asset_payload",
                    422,
                    {"index": idx},
                )
            required_payload_fields = (
                ("code", "name", "sql", "params_schema", "owner")
                if cat == "sql_template"
                else ("code", "name", "description")
            )
            missing_payload = [
                f for f in required_payload_fields if asset_payload.get(f) is None
            ]
            if missing_payload:
                raise VangoghError(
                    "FEEDBACK_BAD_ASSET_PAYLOAD",
                    f"candidate[{idx}].asset_payload 缺字段: {','.join(missing_payload)}",
                    422,
                    {"index": idx, "missing": missing_payload},
                )
            try:
                validate_asset_payload(cat, asset_payload)
            except VangoghError as exc:
                raise VangoghError(
                    "FEEDBACK_BAD_ASSET_PAYLOAD",
                    f"candidate[{idx}].asset_payload 不满足 {cat} 资产契约: {exc.message}",
                    422,
                    {"index": idx, "err_code": exc.code},
                ) from exc
        cid = c["id"]
        if cid in seen_ids:
            raise VangoghError(
                "FEEDBACK_DUP_ID", f"candidate.id={cid!r} 重复", 422, {"id": cid}
            )
        seen_ids.add(cid)


def _feedback_audit_details(
    *,
    actor: str | None,
    feedback_id: int | None,
    batch_id: str,
    source_session_hash: str | None,
    candidates: list[dict[str, Any]],
    deduped: bool,
    session_scenario: str | None,
    expected_outcome: str | None,
) -> dict[str, Any]:
    return {
        "actor": actor,
        "feedback_id": feedback_id,
        "batch_id": batch_id,
        "source_session_hash": source_session_hash,
        "candidate_ids": [str(c.get("id")) for c in candidates if c.get("id")],
        "deduped": deduped,
        "session_scenario_len": len(session_scenario or ""),
        "expected_outcome_len": len(expected_outcome or ""),
    }


async def _add_submit_feedback_audit(
    session: AsyncSession,
    *,
    ctx: TokenCtx,
    role: RolePack,
    req: SubmitFeedbackReq,
    feedback_id: int | None,
    deduped: bool,
) -> None:
    """同事务追加 submit_feedback 审计记录，与业务写入一起 commit。"""
    await write_audit(
        session,
        token_hash=ctx.token_hash,
        role_pack_id=role.id,
        role_code=role.code,
        tool="submit_feedback",
        payload=req.batch_id,
        tables=None,
        ok=True,
        err_code="DEDUPED" if deduped else None,
        latency_ms=None,
        rows_returned=len(req.candidates),
        details=_feedback_audit_details(
            actor=ctx.user_label,
            feedback_id=feedback_id,
            batch_id=req.batch_id,
            source_session_hash=req.source_session_hash,
            candidates=req.candidates,
            deduped=deduped,
            session_scenario=req.session_scenario,
            expected_outcome=req.expected_outcome,
        ),
        commit=False,
    )


async def submit_feedback(
    session: AsyncSession, ctx: TokenCtx, req: SubmitFeedbackReq
) -> dict[str, Any]:
    role = await resolve_role(session, ctx, req.role_code)
    _validate_feedback_candidates(req.candidates)
    scenario, outcome = _validate_session_context(req)

    # batch_id 幂等：客户端重试时不会重复写入同一批反馈
    existing = (
        await session.execute(
            select(Feedback).where(Feedback.batch_id == req.batch_id)
        )
    ).scalars().first()
    if existing is not None:
        await _add_submit_feedback_audit(
            session,
            ctx=ctx,
            role=role,
            req=req,
            feedback_id=existing.id,
            deduped=True,
        )
        await session.commit()
        return {
            "accepted": 0,
            "deduped": len(req.candidates),
            "feedback_id": existing.id,
        }

    row = Feedback(
        token_hash=ctx.token_hash,
        user_label=ctx.user_label,
        role_pack_id=role.id,
        batch_id=req.batch_id,
        candidates_json=req.candidates,
        session_scenario=scenario,
        expected_outcome=outcome,
        status="new",
    )
    session.add(row)
    await session.flush()
    await _add_submit_feedback_audit(
        session,
        ctx=ctx,
        role=role,
        req=req,
        feedback_id=row.id,
        deduped=False,
    )
    await session.commit()
    await session.refresh(row)
    # 旁路推送飞书审批卡片（deduped 重试路径不推）；任何异常不影响提报返回。
    try:
        lark_notify.schedule_notify(row.id)
    except Exception:  # noqa: BLE001
        pass
    return {"accepted": len(req.candidates), "deduped": 0, "feedback_id": row.id}


async def get_system_agent(
    session: AsyncSession, _ctx: TokenCtx, req: GetSystemAgentReq
) -> dict[str, Any]:
    """拉取已发布（active）的全局 agent（Chunk 13）。token 鉴权由 _auth_dep 完成。

    传 `local_checksum` 命中时返回 `not_modified`，避免重复传输 markdown。
    """
    row = (
        await session.execute(
            select(SystemAgent)
            .where(SystemAgent.name == req.name, SystemAgent.status == "active")
        )
    ).scalar_one_or_none()
    if row is None:
        raise VangoghError(
            "SYSTEM_AGENT_NOT_FOUND",
            f"全局 agent {req.name} 无 active 版本",
            404,
        )
    if req.local_checksum and req.local_checksum == row.checksum:
        return {
            "status": "not_modified",
            "name": row.name,
            "version": row.version,
            "checksum": row.checksum,
        }
    return {
        "name": row.name,
        "version": row.version,
        "checksum": row.checksum,
        "content_md": row.content_md,
    }


# ----------------------------- 提案池 -----------------------------

async def list_pending_change_proposals(
    session: AsyncSession,
    _ctx: TokenCtx,
    req: ListPendingChangeProposalsReq,
) -> dict[str, Any]:
    """供本地 agent 扫描提案池；仅返回 draft / proposed 两种状态。"""
    items = await change_proposal_svc.list_proposals(
        session,
        status=("draft", "proposed"),
        target_kind=req.target_kind,
        limit=req.limit,
    )
    return {
        "items": [
            {
                "proposal_id": r["id"],
                "source_feedback_id": r["source_feedback"],
                "created_by": r["created_by"],
                "target_kind": r["target_kind"],
                "target_code": r["target_code"],
                "kind": r["kind"],
                "summary": r["summary"],
                "status": r["status"],
                "revision_count": r["revision_count"],
                "latest_revision": r["latest_revision"],
            }
            for r in items
        ]
    }


async def get_change_proposal(
    session: AsyncSession, _ctx: TokenCtx, req: GetChangeProposalReq
) -> dict[str, Any]:
    """agent 拉这一个就有完整上下文：proposal + base_payload + revisions。"""
    return await change_proposal_svc.get_proposal(session, req.proposal_id)


async def submit_change_proposal_revision(
    session: AsyncSession,
    _ctx: TokenCtx,
    req: SubmitChangeProposalRevisionReq,
) -> dict[str, Any]:
    """本地 agent 推送合并提案；不会自动 apply，运营在后台确认。"""
    revision = await change_proposal_svc.add_revision(
        session,
        proposal_id=req.proposal_id,
        source="agent",
        author=req.agent_label,
        payload=req.payload,
        rationale=req.rationale,
        model_name=req.model_name,
    )
    return {"revision_id": revision.id, "proposal_status": "proposed"}


# ----------------------------- 反馈素材池 -----------------------------

async def list_feedback_materials(
    session: AsyncSession,
    _ctx: TokenCtx,
    req: ListFeedbackMaterialsReq,
) -> dict[str, Any]:
    """供 Agent 扫描素材池；默认排除 archived，但包含 consumed。"""
    items = await feedback_material_svc.list_materials(
        session,
        status=req.status,
        target_kind=req.target_kind,
        limit=req.limit,
    )
    return {"items": items}


async def get_feedback_material(
    session: AsyncSession, _ctx: TokenCtx, req: GetFeedbackMaterialReq
) -> dict[str, Any]:
    return await feedback_material_svc.get_material(session, req.material_id)


async def propose_from_feedback_material(
    session: AsyncSession,
    ctx: TokenCtx,
    req: ProposeFromFeedbackMaterialReq,
) -> dict[str, Any]:
    """提交人取已验证 token，不采信客户端自报的 agent_label（那是拟稿的 agent）。"""
    return await feedback_material_svc.propose_from_material(
        session,
        material_id=req.material_id,
        target_kind=req.target_kind,
        target_code=req.target_code,
        kind=req.kind,
        payload=req.payload,
        agent_label=req.agent_label,
        created_by=ctx.actor_label,
        model_name=req.model_name,
        rationale=req.rationale,
    )


async def archive_feedback_material(
    session: AsyncSession,
    _ctx: TokenCtx,
    req: ArchiveFeedbackMaterialReq,
) -> dict[str, Any]:
    row = await feedback_material_svc.archive_material(
        session,
        material_id=req.material_id,
        actor=req.actor,
        reason=req.reason,
    )
    return {"ok": True, "material_id": row.id, "status": row.status}


# ----------------------------- 个人偏好同步 -----------------------------

async def _record_pref_revision(
    session: AsyncSession,
    *,
    token_id: int,
    version: int,
    content_hash: str,
    content: str,
    source_client: str,
) -> None:
    """同事务追加一份 revision 并裁剪到 keep 上限。"""
    session.add(
        UserPreferenceRevision(
            token_id=token_id,
            version=version,
            content_hash=content_hash,
            content_snapshot=content,
            source_client=source_client,
        )
    )
    # 裁剪：保留 keep 份最新，其余删除。版本号单调递增，按 version desc 取阈值即可。
    threshold = (
        await session.execute(
            select(UserPreferenceRevision.version)
            .where(UserPreferenceRevision.token_id == token_id)
            .order_by(UserPreferenceRevision.version.desc())
            .offset(_PREF_REVISIONS_KEEP)
            .limit(1)
        )
    ).scalar_one_or_none()
    if threshold is not None:
        await session.execute(
            UserPreferenceRevision.__table__.delete().where(
                UserPreferenceRevision.token_id == token_id,
                UserPreferenceRevision.version <= threshold,
            )
        )


async def get_preference(
    session: AsyncSession, ctx: TokenCtx, req: GetPreferenceReq
) -> dict[str, Any]:
    """拉取当前 token 的偏好。命中 local_version → not_modified。

    未初始化时返回 version=0 的空文档，客户端据此判定首次同步。
    """
    row = (
        await session.execute(
            select(UserPreference).where(UserPreference.token_id == ctx.token_id)
        )
    ).scalar_one_or_none()
    if row is None:
        return {
            "status": "empty",
            "version": 0,
            "content": "",
            "hash": "",
            "sync_enabled": True,
            "updated_at": None,
        }
    if req.local_version is not None and req.local_version == row.version:
        return {
            "status": "not_modified",
            "version": row.version,
            "hash": row.content_hash,
            "sync_enabled": row.sync_enabled,
        }
    return {
        "status": "ok",
        "version": row.version,
        "content": row.content,
        "hash": row.content_hash,
        "sync_enabled": row.sync_enabled,
        "source_client": row.source_client,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def put_preference(
    session: AsyncSession, ctx: TokenCtx, req: PutPreferenceReq
) -> dict[str, Any]:
    """乐观锁写入偏好。base_version 与 server 不一致返 PREF_CONFLICT。"""
    if len(req.content.encode("utf-8")) > _PREF_MAX_BYTES:
        raise VangoghError(
            "PREF_TOO_LARGE",
            f"偏好内容超过 {_PREF_MAX_BYTES} 字节上限，请先整理",
            422,
            {"max_bytes": _PREF_MAX_BYTES},
        )
    source_client = _normalize_source_client(req.source_client)
    new_hash = sha256_hex(req.content)

    row = (
        await session.execute(
            select(UserPreference).where(UserPreference.token_id == ctx.token_id)
        )
    ).scalar_one_or_none()

    if row is None:
        # 首次写入：base_version 必须为 0
        if req.base_version != 0:
            raise VangoghError(
                "PREF_CONFLICT",
                "首次写入要求 base_version=0",
                422,
                {
                    "server_version": 0,
                    "server_content": "",
                    "server_hash": "",
                },
            )
        new_version = 1
        session.add(
            UserPreference(
                token_id=ctx.token_id,
                content=req.content,
                content_hash=new_hash,
                version=new_version,
                source_client=source_client,
                sync_enabled=True,
            )
        )
    else:
        if req.base_version != row.version:
            raise VangoghError(
                "PREF_CONFLICT",
                f"base_version={req.base_version} 落后于 server.version={row.version}",
                422,
                {
                    "server_version": row.version,
                    "server_content": row.content,
                    "server_hash": row.content_hash,
                },
            )
        # 内容未变：直接幂等返回，不递增 version、不落 revision
        if row.content_hash == new_hash:
            return {
                "status": "unchanged",
                "version": row.version,
                "hash": row.content_hash,
            }
        new_version = row.version + 1
        row.content = req.content
        row.content_hash = new_hash
        row.version = new_version
        row.source_client = source_client

    await _record_pref_revision(
        session,
        token_id=ctx.token_id,
        version=new_version,
        content_hash=new_hash,
        content=req.content,
        source_client=source_client,
    )
    await session.commit()
    return {"status": "ok", "version": new_version, "hash": new_hash}


async def set_preference_sync(
    session: AsyncSession, ctx: TokenCtx, req: SetPreferenceSyncReq
) -> dict[str, Any]:
    """仅切 sync_enabled；不动 content/version。"""
    source_client = _normalize_source_client(req.source_client)
    row = (
        await session.execute(
            select(UserPreference).where(UserPreference.token_id == ctx.token_id)
        )
    ).scalar_one_or_none()
    if row is None:
        # 还没写过偏好就切开关：物化一条空记录承载状态
        session.add(
            UserPreference(
                token_id=ctx.token_id,
                content="",
                content_hash=sha256_hex(""),
                version=0,
                source_client=source_client,
                sync_enabled=req.enabled,
            )
        )
    else:
        row.sync_enabled = req.enabled
    await session.commit()
    return {"status": "ok", "enabled": req.enabled}


# ----------------------------- 工具注册表 -----------------------------

# 单一事实：REST 路由 `POST /mcp/v1/{tool}` 与 MCP JSON-RPC `tools/list`/`tools/call`
# 都从这里派生。新增工具只需在此列一行，schema 由 Pydantic 自动反射。
_DEFS: tuple[ToolDef, ...] = (
    ToolDef(
        "list_role_packs",
        "列出当前 token 授权的全部角色包及版本",
        ListRolePacksReq,
        list_role_packs,
    ),
    ToolDef(
        "get_role_pack",
        "拉取指定角色包的完整 manifest（含 ACL、metric、method、sql_template 等）；"
        "传 local_version 命中时返回 not_modified",
        GetRolePackReq,
        get_role_pack,
    ),
    ToolDef(
        "list_tables",
        "列出当前角色 ACL 内的所有业务表元数据（不含字段明细）",
        RoleScopedReq,
        list_tables,
    ),
    ToolDef(
        "check_role_reachability",
        "对当前角色 ACL 内的所有业务表跑 LIMIT 0 探针，"
        "返回 {tables_ok, tables_unreachable:[{table,code,hint,fix_command?}]}；"
        "调用方据此在取数前确认数据源可达边界",
        RoleScopedReq,
        check_role_reachability,
    ),
    ToolDef(
        "describe_table",
        "返回指定表的字段元数据，列已按 ACL 过滤",
        DescribeTableReq,
        describe_table,
    ),
    ToolDef(
        "run_template_sql",
        "用角色包内登记的 sql_template + 参数渲染并执行只读查询",
        RunTemplateReq,
        run_template_sql,
        self_audited=True,
    ),
    ToolDef(
        "run_query",
        "执行只读 SQL（自由文本），经 SQL 安全校验 + ACL 校验 + 自动 LIMIT 后落到业务库",
        RunQueryReq,
        run_query,
        self_audited=True,
    ),
    ToolDef(
        "submit_feedback",
        "上报本轮 data-collector 提炼的候选变更（metric/sql_template/method/table_doc）；"
        "batch_id 幂等",
        SubmitFeedbackReq,
        submit_feedback,
        self_audited=True,
    ),
    ToolDef(
        "get_system_agent",
        "拉取已发布（active）的全局 system agent markdown；传 local_checksum 命中时返回 not_modified",
        GetSystemAgentReq,
        get_system_agent,
    ),
    ToolDef(
        "list_pending_change_proposals",
        "扫描待处理的内容变更提案池（status in draft/proposed）",
        ListPendingChangeProposalsReq,
        list_pending_change_proposals,
    ),
    ToolDef(
        "get_change_proposal",
        "拉取单条变更提案的完整上下文（base_payload + revisions）",
        GetChangeProposalReq,
        get_change_proposal,
    ),
    ToolDef(
        "submit_change_proposal_revision",
        "向已有提案推送一份新的合并稿；不会自动 apply，运营端确认",
        SubmitChangeProposalRevisionReq,
        submit_change_proposal_revision,
    ),
    ToolDef(
        "list_feedback_materials",
        "扫描反馈素材池（默认排除 archived）",
        ListFeedbackMaterialsReq,
        list_feedback_materials,
    ),
    ToolDef(
        "get_feedback_material",
        "拉取单条反馈素材的完整内容",
        GetFeedbackMaterialReq,
        get_feedback_material,
    ),
    ToolDef(
        "propose_from_feedback_material",
        "由反馈素材生成一条变更提案，进入运营审核池",
        ProposeFromFeedbackMaterialReq,
        propose_from_feedback_material,
    ),
    ToolDef(
        "archive_feedback_material",
        "归档一条反馈素材，标记不再消费",
        ArchiveFeedbackMaterialReq,
        archive_feedback_material,
    ),
    ToolDef(
        "get_preference",
        "拉取当前 token 的个人偏好 markdown；传 local_version 命中时返回 not_modified",
        GetPreferenceReq,
        get_preference,
    ),
    ToolDef(
        "put_preference",
        "乐观锁写入个人偏好；base_version 与 server 不一致返 PREF_CONFLICT，"
        "附 server_content 供客户端走冲突合并流程",
        PutPreferenceReq,
        put_preference,
    ),
    ToolDef(
        "set_preference_sync",
        "切换当前 token 的偏好同步开关；关闭后客户端不再拉/推",
        SetPreferenceSyncReq,
        set_preference_sync,
    ),
)


TOOL_REGISTRY: dict[str, ToolDef] = {td.name: td for td in _DEFS}


__all__ = ["TOOL_REGISTRY", "ToolDef"]
