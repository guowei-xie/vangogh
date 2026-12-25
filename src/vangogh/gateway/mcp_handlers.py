"""MCP 工具的业务实现。"""
from __future__ import annotations

import asyncio
import re
from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlglot import expressions as exp

from vangogh.admin.services import feedback_material_svc
from vangogh.common import business_store, lark_notify
from vangogh.common.asset_validation import validate_asset_payload
from vangogh.common.auth import TokenCtx, resolve_role
from vangogh.common.config import get_config
from vangogh.common.errors import TemplateNotFound, TemplateNotInRole, VangoghError
from vangogh.common.hashing import canonical_json, sha256_hex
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
from vangogh.gateway.instructions import ROLE_CODE_BRIEF
from vangogh.gateway.query_service import (
    QueryActor,
    ResultLimits,
    describe_table_for_acl,
    list_tables_for_acl,
    load_tables_meta,
    render_template_row,
    run_guarded_select,
)
from vangogh.gateway.registry import READ_ONLY, ToolAnnotations, ToolDef
from vangogh.gateway.request_meta import current_request_meta
from vangogh.gateway.role_pack import fetch_manifest_for, list_user_role_packs
from vangogh.gateway.usage_digest import load_usage_digest

#: check_role_reachability：本地表探测的并发上限与总时限（秒）
PROBE_CONCURRENCY = 4
PROBE_TOTAL_TIMEOUT_S = 20.0


class _Req(BaseModel):
    """所有工具请求的基类：不认识的参数直接报错（BAD_REQUEST 里列出可用参数名）。

    以前多余参数会被静默丢掉，模型把 ``table_name`` 写成 ``tabel`` 也不报错，只会拿到
    「缺少必填参数」或者干脆按默认值跑，排查时看不出是参数名写错了。
    """

    model_config = ConfigDict(extra="forbid")


def _role_code_field() -> Any:
    return Field(description=ROLE_CODE_BRIEF)


def _also_required(*names: str):
    """schema 里标成必填、但校验仍交给 handler（保留原有的业务错误码与提示）。"""

    def extra(schema: dict[str, Any]) -> None:
        req = schema.setdefault("required", [])
        req.extend(n for n in names if n not in req)

    return extra


class ListRolePacksReq(_Req):
    pass


class GetRolePackReq(_Req):
    role_code: str = _role_code_field()
    local_version: str | None = Field(
        default=None,
        description="本地缓存的角色包版本号；与服务端一致时只返回 not_modified，省去整份 manifest",
    )


class RoleScopedReq(_Req):
    role_code: str = _role_code_field()


class DescribeTableReq(RoleScopedReq):
    # 同时接受 `table` 与 `table_name`：与角色包 ACL JSON 字段名（table_name）对齐，
    # 避免调用方根据 list_tables / get_role_pack 的输出直接构造请求时被字段名差异绊倒。
    table: str = Field(
        validation_alias=AliasChoices("table", "table_name"),
        description="表名，取 list_tables 返回的 name，不带库名前缀（也接受参数名 table_name）",
    )


class RunTemplateReq(RoleScopedReq):
    template_id: str = Field(
        description=(
            "SQL 模板编号，取角色说明（角色技能或会话注入）里列出的模板编号；只能用当前角色的模板，"
            "填错时报错会列出该角色全部可用模板"
        ),
    )
    params: dict[str, Any] = Field(
        default_factory=dict,
        description="模板参数，键和类型按该模板的 params_schema 填；参数不合法时报 TEMPLATE_PARAM_INVALID 并给出可选值样例",
    )


class RunQueryReq(RoleScopedReq):
    sql: str = Field(
        description=(
            "一条只读 SELECT。本地业务库的方言与引号写法见服务说明，字符串一律用单引号；"
            "不要带库名前缀；一条 SQL 只能引用同一数据源的表；不写 LIMIT 时网关自动加"
        ),
    )


class SubmitFeedbackReq(RoleScopedReq):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra=_also_required("session_scenario", "expected_outcome", "candidates"),
    )
    batch_id: str = Field(
        min_length=1, max_length=64,
        description=(
            "本批反馈的编号，最多 64 字符，建议「时间:角色:随机后缀」。同一 token 用同一编号重复提交"
            "同样的内容按幂等处理；内容不同会报 FEEDBACK_BATCH_CONFLICT"
        ),
    )
    source_session_hash: str | None = Field(
        default=None, description="来源会话的哈希，用于把同一会话的多批反馈串起来；可不填",
    )
    # 批次级上下文：data-collector 强制生成；后端二次校验，留 None 兜底防 Pydantic 抛 422
    session_scenario: str | None = Field(
        default=None,
        description="本轮会话的需求、问题与现状摘要（必填，最多 2000 字）",
    )
    expected_outcome: str | None = Field(
        default=None,
        description="期望效果与可验证的验收条件（必填，最多 1000 字）",
    )
    candidates: list[dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "候选变更，1 到 5 条。每条必须有 id、category、summary、diff_or_new；"
            "category 取 metric / sql_template / method / table_doc / infra_bug"
        ),
    )
    ops_notes: Any = Field(
        default=None,
        description="给运营看的备注；网关不使用，可不填（兼容反馈暂存文件原样提交）",
    )


class GetSystemAgentReq(_Req):
    name: str = Field(description="全局 agent 名称，如 data-collector")
    local_checksum: str | None = Field(
        default=None, description="本地副本的校验和；与服务端一致时只返回 not_modified",
    )


# source_client 仅作埋点，不参与合并语义判定。
_PREF_SOURCE_CLIENTS = ("claude", "codex", "cursor", "admin", "unknown")
# 偏好上限按「字」计（与客户端 _shared/sync_pref.PREF_MAX_CHARS 一致）：偏好每个会话都会
# 原样注入给模型，太长既占上下文也不利于用户自己维护。只拦**新写入**，存量超长的照常可读。
_PREF_MAX_CHARS = 1000
_PREF_REVISIONS_KEEP = 20


def _normalize_source_client(value: str | None) -> str:
    if value in _PREF_SOURCE_CLIENTS:
        return value  # type: ignore[return-value]
    return "unknown"


_SOURCE_CLIENT_DESC = "写入方客户端，取 claude / codex，只用于统计；可不填"


class GetPreferenceReq(_Req):
    local_version: int | None = Field(
        default=None, description="本地已同步的版本号；与服务端一致时只返回 not_modified",
    )


class PutPreferenceReq(_Req):
    content: str = Field(description=f"完整的偏好 markdown（整份替换，不是追加），最多 {_PREF_MAX_CHARS} 字")
    base_version: int = Field(
        description="本次修改基于的服务端版本号；服务端已被别处改过时返回 PREF_CONFLICT，先重新拉取再合并",
    )
    source_client: str | None = Field(default=None, description=_SOURCE_CLIENT_DESC)


class SetPreferenceSyncReq(_Req):
    enabled: bool = Field(description="true 开启跨设备同步，false 关闭（关闭后客户端不再拉取或推送）")
    source_client: str | None = Field(default=None, description=_SOURCE_CLIENT_DESC)


# ----------------------------- 工具实现 -----------------------------

class GetUsageDigestReq(_Req):
    days: int = Field(default=30, ge=1, le=90, description="统计最近多少天的取数记录，1 到 90，默认 30")
    max_sql_samples: int = Field(
        default=30, ge=0, le=50,
        description="最多返回多少条去重后的 SQL 原文样本，0 到 50，默认 30；填 0 只要统计数字",
    )


async def list_role_packs(
    session: AsyncSession, ctx: TokenCtx, _: ListRolePacksReq
) -> list[dict[str, str]]:
    return await list_user_role_packs(session, ctx.role_pack_ids, ctx.token_id)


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
    """列出当前角色 ACL 内的所有业务表；投影实现见 query_service。

    MCP 通道只给一句话简介：完整说明可能很长，几十张表叠起来会占满上下文，
    选好表之后要细节用 describe_table。对外接口仍返回完整 description。
    """
    role = await resolve_role(session, ctx, req.role_code)
    acl = await load_role_acl(session, role)
    tables = await list_tables_for_acl(session, acl)
    return [{**t, "description": brief_description(t.get("description") or "")} for t in tables]


_BRIEF_MAX_CHARS = 80
_SENTENCE_END = re.compile(r"[。！？!?\n]|；|;\s|\.\s")


def brief_description(text: str) -> str:
    """取首句，最多 80 字；后面还有内容时以省略号结尾，让模型知道还有下文。"""
    text = text.strip()
    m = _SENTENCE_END.search(text)
    first, rest = (text[: m.start()].strip(), text[m.end():].strip()) if m else (text, "")
    if not first:
        first, rest = text, ""
    if len(first) > _BRIEF_MAX_CHARS:
        return first[:_BRIEF_MAX_CHARS] + "…"
    return first + ("…" if rest else "")


async def check_role_reachability(
    session: AsyncSession, ctx: TokenCtx, req: RoleScopedReq
) -> dict[str, Any]:
    """对当前角色 ACL 内所有表跑 LIMIT 0 探针，返回可达性快照。

    设计动机：调用方（典型场景：客户端 ask 命令的准备阶段）需要在第一次取数前就
    知道"元数据登记但底层不可达"的表清单，避免按预设 SQL 调用后才发现塌方。

    探针选择 ``SELECT 1 FROM `<table>` LIMIT 0``，引擎只做表解析不扫数据；命中 BACKEND_TABLE_MISSING / BACKEND_COLUMN_MISSING /
    BACKEND_SQL_ERROR / BUSINESS_DB_UNAVAILABLE 等错误码会被原样收集，调用方
    可直接读取 hint 字段做下一步处置。

    返回的 ``tables_unreachable`` 复用了顶层 BACKEND_* 错误的 details 字段，
    不另起一套 schema，避免调用方维护两份错误码翻译表。
    """
    from datetime import datetime, timezone

    role = await resolve_role(session, ctx, req.role_code)
    acl = await load_role_acl(session, role)
    meta_rows = await load_tables_meta(session, acl.allowed_tables.keys())
    results: dict[str, dict[str, Any] | None] = {}
    probes: dict[str, str] = {}

    for table in sorted(acl.allowed_tables.keys()):
        # 远程数据源的表不打本地业务库（那只会误报 BACKEND_TABLE_MISSING），
        # 也不发远端请求（探活跑在每次会话启动，会烧掉远端限流配额）——
        # 只校验 config 段可用；真实故障留给查询时的可枚举错误码兜住。
        mr = meta_rows.get(table)
        if mr is not None and not mr.enabled:
            results[table] = {
                "table": table,
                "code": "TABLE_ARCHIVED",
                "hint": f"表 {table} 已下线，请从角色包授权中移除",
            }
            continue
        if mr is not None and mr.source_code:
            cfg = get_config().data_sources.get(mr.source_code)
            if cfg is not None and cfg.enabled and cfg.base_url:
                results[table] = None
            else:
                results[table] = {
                    "table": table,
                    "code": "DATA_SOURCE_UNAVAILABLE",
                    "hint": f"远程数据源 {mr.source_code} 未配置或未启用"
                    f"（config.ini [data_source.{mr.source_code}]）",
                }
            continue
        # ACL 表名已是注册键，由 load_role_acl 给出，无外部输入；仍交给 sqlglot 按业务库
        # 方言加引号，让含保留字 / 非 ASCII 的表名也能解析。
        probes[table] = (
            exp.select("1").from_(exp.table_(table, quoted=True)).limit(0)
            .sql(dialect=business_store.dialect())
        )

    # 本地表并发探测：以前逐表串行，业务库卡住时最坏要「表数 × 单条超时」。现在限并发
    # （不占满连接池）并设总时限，到点还没回来的表标 PROBE_TIMEOUT。
    sem = asyncio.Semaphore(PROBE_CONCURRENCY)

    async def _probe(table: str, sql: str) -> None:
        async with sem:
            try:
                await execute_select(sql)
                results[table] = None
            except VangoghError as e:
                entry: dict[str, Any] = {"table": table, "code": e.code}
                for k in ("hint", "engine_message_excerpt"):
                    v = (e.details or {}).get(k)
                    if v:
                        entry[k] = v
                results[table] = entry

    tasks = {t: asyncio.ensure_future(_probe(t, sql)) for t, sql in probes.items()}
    if tasks:
        _, pending = await asyncio.wait(tasks.values(), timeout=PROBE_TOTAL_TIMEOUT_S)
        for task in pending:
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
        for table in tasks:
            if table not in results:
                results[table] = {
                    "table": table,
                    "code": "PROBE_TIMEOUT",
                    "hint": f"{PROBE_TOTAL_TIMEOUT_S:g} 秒内没有探测完，业务库可能繁忙或不可达；"
                    "可稍后重试，持续出现请联系平台运维",
                }

    tables_ok = [t for t in sorted(results) if results[t] is None]
    tables_unreachable = [results[t] for t in sorted(results) if results[t] is not None]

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
    """MCP 链路薄封装；完整管道见 gateway/query_service.run_guarded_select。

    结果上限（行数 / 大小 / 单元格）只给模型通道：REST 通道的调用方是脚本，结果进脚本的
    内存或文件，套上模型上下文的上限只会把取数悄悄截短。通道未知时按模型通道处理。
    """
    actor = QueryActor(
        token_hash=ctx.token_hash, role_pack_id=role.id, role_code=role.code
    )
    limits = None if current_request_meta().get("transport") == "rest" else ResultLimits.for_mcp()
    return await run_guarded_select(
        session, actor, acl, raw_sql, tool_name,
        audit_details=audit_details, limits=limits,
    )


async def run_template_sql(
    session: AsyncSession, ctx: TokenCtx, req: RunTemplateReq
) -> dict[str, Any]:
    role = await resolve_role(session, ctx, req.role_code)
    acl = await load_role_acl(session, role)
    manifest, _, _ = await fetch_manifest_for(session, ctx, role)
    allowed_templates = {
        item["id"]: str(item.get("name") or "")
        for item in manifest.get("sql_templates", []) if item.get("id")
    }
    if req.template_id not in allowed_templates:
        # 带上可用模板：模型看不到角色包本身，Codex 端的模板文件也按哈希命名，报错是它能拿到清单的地方
        raise TemplateNotInRole(req.template_id, role.code, allowed_templates)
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
    # 记下模板 code：SQL 原文是渲染后的，不记这一项就无法统计「哪些模板被用得最多」。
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
        non_text = [f for f in ("summary", "diff_or_new") if not isinstance(c[f], str)]
        if non_text:
            raise VangoghError(
                "FEEDBACK_BAD_SHAPE",
                f"candidate[{idx}] 字段须为文本: {','.join(non_text)}",
                422,
                {"index": idx, "fields": non_text},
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

    candidates = [feedback_material_svc.strip_reviewer_keys(c) for c in req.candidates]
    # batch_id 幂等：同一 token 重试同一批时不重复入库。判重范围限定在本 token——
    # 批次号是客户端按「时间 + 角色」生成的，两个人同一分钟提交同一角色会撞号，
    # 以前全局判重会把后一个人的反馈静默丢掉、还回给他别人的 feedback_id。
    existing = (
        await session.execute(
            select(Feedback)
            .where(Feedback.batch_id == req.batch_id)
            .where(Feedback.token_hash == ctx.token_hash)
        )
    ).scalars().first()
    if existing is not None and canonical_json(existing.candidates_json) != canonical_json(candidates):
        raise VangoghError(
            "FEEDBACK_BATCH_CONFLICT",
            f"批次号 {req.batch_id} 已经提交过另一批内容不同的反馈。"
            "如果这是新的一批，请换一个批次号（例如加随机后缀）后重新提交；如果是重试，请原样提交上一次的内容。",
            409,
            {"batch_id": req.batch_id, "feedback_id": existing.id},
        )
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
        # 审批人修正字段只能由审批写入，提交时剥掉防伪造
        candidates_json=candidates,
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
    if len(req.content.strip()) > _PREF_MAX_CHARS:
        raise VangoghError(
            "PREF_TOO_LARGE",
            f"偏好内容 {len(req.content.strip())} 字，超过 {_PREF_MAX_CHARS} 字上限，请精简后再写入",
            422,
            {"max_chars": _PREF_MAX_CHARS},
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
                "服务端还没有偏好，首次写入时 base_version 要填 0",
                422,
                {"server_version": 0, "server_hash": ""},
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
        # 内容与服务端相同：不论 base_version 是多少都算已同步。客户端首次同步时本地
        # 版本号是 0，若这里先判版本，两边内容一样也会被判冲突。
        if row.content_hash == new_hash:
            return {
                "status": "unchanged",
                "version": row.version,
                "hash": row.content_hash,
            }
        if req.base_version != row.version:
            raise VangoghError(
                "PREF_CONFLICT",
                f"服务端偏好已被更新（当前版本 {row.version}，你基于的是 {req.base_version}）；"
                "先用 get_preference 拉取最新内容，合并后再写",
                422,
                # 不带服务端原文：偏好是个人语料，错误体会进日志和审计；需要时 get_preference 取
                {"server_version": row.version, "server_hash": row.content_hash},
            )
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


async def get_usage_digest(
    session: AsyncSession, ctx: TokenCtx, req: GetUsageDigestReq
) -> dict[str, Any]:
    """当前 token 最近 N 天成功取数的使用摘要，供客户端梳理个人偏好时参考。"""
    return await load_usage_digest(
        session, ctx.token_hash, days=req.days, max_sql_samples=req.max_sql_samples
    )


# ----------------------------- 工具注册表 -----------------------------

# 单一事实：REST 路由 `POST /mcp/v1/{tool}` 与 MCP JSON-RPC `tools/list`/`tools/call`
# 都从这里派生。新增工具只需在此列一行，schema 由 Pydantic 自动反射。
# 写入类工具的性质标注。按 MCP 规范：destructive=会覆盖/删除已有数据；
# idempotent=同样参数重复调用不会多产生效果；open_world=会触达本服务之外的系统。
_WRITE_IDEMPOTENT = ToolAnnotations(read_only=False, idempotent=True)
_WRITE_OVERWRITE = ToolAnnotations(read_only=False, destructive=True, idempotent=True)

_DEFS: tuple[ToolDef, ...] = (
    ToolDef(
        "list_role_packs",
        "列出当前 token 被授权的全部角色：编码（code）、名称、说明和版本。"
        "不确定 role_code 填什么时先调它；其它工具的 role_code 必须逐字使用这里返回的 code。"
        "只返回角色概要；角色的完整内容（指标、模板、表权限）已由客户端在会话启动时注入，不必另取。",
        ListRolePacksReq,
        list_role_packs,
        annotations=READ_ONLY,
    ),
    ToolDef(
        "get_role_pack",
        "客户端脚本专用（只走 REST，模型看不到）：拉取一个角色包的完整内容，包括可查的表与列权限、"
        "指标口径、分析方法、SQL 模板。数据量大，由客户端在会话启动时缓存并注入；"
        "传 local_version 且版本未变时只返回 not_modified。",
        GetRolePackReq,
        get_role_pack,
        annotations=READ_ONLY,
        model_visible=False,
    ),
    ToolDef(
        "list_tables",
        "列出当前角色能查的全部业务表：表名（name）、一句话用途简介、敏感级别、所在数据源（source）和告警。"
        "取数的第一步，用来决定查哪张表。source=local 的表按服务说明里的本地方言写 SQL，其它 source 按该数据源方言；"
        "不同 source 的表不能写在同一条 SQL 里。不含列信息，表的完整说明、列名和类型用 describe_table。",
        RoleScopedReq,
        list_tables,
        annotations=READ_ONLY,
        hits_backend=True,
    ),
    ToolDef(
        "check_role_reachability",
        "逐张检查当前角色能查的表此刻是否可用（只探测，不读数据）。返回 tables_ok（可用的表）和 "
        "tables_unreachable（不可用的表，每项带 table、code 和处理建议 hint）。"
        "适合在一次较大的分析开始前确认数据边界，或某张表连复购错时判断是不是数据源问题；"
        "不要每次取数前都调。不可用的表属于平台问题，告诉用户即可，不要换表硬绕。",
        RoleScopedReq,
        check_role_reachability,
        annotations=READ_ONLY,
    ),
    ToolDef(
        "describe_table",
        "返回一张表的结构：表说明、数据源（source）和列清单（列名、类型、含义），"
        "只包含当前角色有权限查的列。写 SQL 前用它确认真实列名，不要凭语义猜列名，"
        "也不要用 SHOW / DESCRIBE / information_schema（会被拒绝）。表名取 list_tables 返回的 name。",
        DescribeTableReq,
        describe_table,
        annotations=READ_ONLY,
        hits_backend=True,
    ),
    ToolDef(
        "run_template_sql",
        "用角色包里登记好的 SQL 模板取数：传模板编号和参数，网关渲染成 SQL 后按只读规则执行。"
        "模板的口径已经过校验，问题能用现成模板回答时优先用它，没有合适模板再用 run_query。"
        "返回 columns、rows、row_count、total_rows、truncated（为 true 表示结果不完整，最前面的 warning 说明怎么处理）、"
        "cells_truncated（被截短的单元格数）；正好取满模板自带的 LIMIT 时带 limit_reached；"
        "远程数据源还会带 source_meta（数据新鲜度）。参数不合法时报 TEMPLATE_PARAM_INVALID 并附可选值样例。",
        RunTemplateReq,
        run_template_sql,
        self_audited=True,
        annotations=READ_ONLY,
        hits_backend=True,
    ),
    ToolDef(
        "run_query",
        "执行一条自己写的只读 SELECT。网关会先做安全校验和权限校验：只能查当前角色有权限的表和列，"
        "不能写入，不能多语句；没写 LIMIT 时只取默认行数，写了超过上限会被压到上限，结果总大小也有上限（具体数字见服务使用说明）。"
        "返回 columns、rows、row_count、total_rows、truncated、cells_truncated（被截短的单元格数）。"
        "truncated 为 true 表示结果不完整，最前面有 warning，网关截断时 rows 只是前几十行样例：先按 warning 处理"
        "（加过滤条件、先聚合或减少列）再回答，用户要全量明细时按服务使用说明导出。"
        "正好取满你自己写的 LIMIT 时 truncated 为 false、limit_reached 为 true，结果是完整的前 N 行。"
        "列名先用 describe_table 确认；有现成模板时优先用 run_template_sql。",
        RunQueryReq,
        run_query,
        self_audited=True,
        annotations=READ_ONLY,
        hits_backend=True,
    ),
    ToolDef(
        "submit_feedback",
        "把本轮分析中发现的口径问题、可复用经验或平台故障，整理成候选变更上报给运营审核（不会直接改动任何资产）。"
        "一批 1 到 5 条，每条要有 id、category、summary、diff_or_new；同一 batch_id 原样重复提交按幂等处理，"
        "内容不同会报 FEEDBACK_BATCH_CONFLICT（换个 batch_id 再交）。"
        "上报前要先脱敏，不要包含用户的个人偏好原文。返回本批的入库结果。",
        SubmitFeedbackReq,
        submit_feedback,
        self_audited=True,
        annotations=_WRITE_IDEMPOTENT,
    ),
    ToolDef(
        "get_system_agent",
        "客户端脚本专用（只走 REST，模型看不到）：拉取平台下发的全局 agent 提示词（如 data-collector）"
        "的当前发布版，供客户端在会话启动时同步本地副本；传 local_checksum 且未变化时只返回 not_modified。",
        GetSystemAgentReq,
        get_system_agent,
        annotations=READ_ONLY,
        model_visible=False,
    ),
    ToolDef(
        "get_preference",
        "客户端脚本专用（只走 REST，模型看不到）：拉取当前用户的个人偏好（markdown）、版本号和同步开关，"
        "供客户端同步本地偏好；传 local_version 且未变化时只返回 not_modified。",
        GetPreferenceReq,
        get_preference,
        annotations=READ_ONLY,
        model_visible=False,
    ),
    ToolDef(
        "put_preference",
        "客户端脚本专用（只走 REST，模型看不到）：用整份内容替换当前用户的个人偏好（不是追加），最多 1000 字。"
        "base_version 必须是所基于的服务端版本；服务端已被别处改过时返回 PREF_CONFLICT，"
        "需先用 get_preference 拉最新内容合并后再写。内容与服务端相同时返回 unchanged。",
        PutPreferenceReq,
        put_preference,
        annotations=_WRITE_OVERWRITE,
        model_visible=False,
    ),
    ToolDef(
        "set_preference_sync",
        "客户端脚本专用（只走 REST，模型看不到）：打开或关闭当前用户个人偏好的跨设备同步。"
        "关闭后客户端不再拉取或推送偏好，本地内容保留。返回切换后的开关状态 enabled。",
        SetPreferenceSyncReq,
        set_preference_sync,
        annotations=_WRITE_IDEMPOTENT,
        model_visible=False,
    ),
    ToolDef(
        "get_usage_digest",
        "客户端脚本专用（只走 REST，模型看不到）：返回当前用户最近若干天成功取数的使用摘要，"
        "包括各角色、表、SQL 模板的调用次数，模板的高频参数值，以及去重后的近期 SQL 原文样本，"
        "供客户端帮用户梳理个人偏好时参考。只统计本人，一次最多扫描最近 2000 条记录（capped 为 true 表示触顶）。",
        GetUsageDigestReq,
        get_usage_digest,
        annotations=READ_ONLY,
        model_visible=False,
    ),
)


TOOL_REGISTRY: dict[str, ToolDef] = {td.name: td for td in _DEFS}


__all__ = ["TOOL_REGISTRY", "ToolDef"]
