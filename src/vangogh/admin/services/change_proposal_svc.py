"""提案池（ChangeProposal）服务：accept 反馈→proposal 草案、agent/人工推 revision、apply 回写资产。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.schemas import ComposeVersionReq, RolePackMetaPatchReq
from vangogh.admin.services import content_svc, role_pack_svc, scope_svc, user_display
from vangogh.common.asset_validation import (
    ASSET_FIELD_TYPES,
    ASSET_REQUIRED_FIELDS,
    validate_asset_payload,
)
from vangogh.common.contract_refs import payload_warnings
from vangogh.common.errors import VangoghError
from vangogh.common.hashing import sha256_hex
from vangogh.common.models import (
    AuditLog,
    ChangeProposal,
    ChangeProposalRevision,
    MethodDef,
    MetricDef,
    RolePack,
    SqlTemplate,
    SystemAgent,
    SystemPromptDef,
    TablesMeta,
    WorkflowDef,
)
from vangogh.common.timebase import utc_iso

ROLE_PACK_VERSION_KIND = "role_pack_version"
ROLE_PACK_META_KIND = "role_pack_meta"
SYSTEM_AGENT_KIND = "system_agent"

# 每种 target_kind 的资产 ORM 元信息：model / 主键属性 / payload key 字段 / 新建默认值。
# required / optional 字段不在此手写，统一从 ASSET_REQUIRED_FIELDS 与 ASSET_FIELD_TYPES 派生
# （见 _ASSET_SPEC），避免三处漂移。
# table_doc 的 payload key (table_name) 与 model 属性 (name) 不同名，单独走 _write_table_doc。
_ASSET_KIND_META: dict[str, dict[str, Any]] = {
    "metric": {"model": MetricDef, "key_attr": "code", "key_field": "code"},
    "method": {
        "model": MethodDef, "key_attr": "code", "key_field": "code",
        "new_defaults": {"params_schema": []},
    },
    "sql_template": {
        "model": SqlTemplate, "key_attr": "code", "key_field": "code",
        "new_defaults": {"params_schema": []},
    },
    "table_doc": {"model": TablesMeta, "key_attr": "name", "key_field": "table_name"},
    "system_prompt": {"model": SystemPromptDef, "key_attr": "code", "key_field": "code"},
    "workflow": {
        "model": WorkflowDef, "key_attr": "code", "key_field": "code",
        "new_defaults": {"contract": {}},
    },
}


def _build_asset_spec() -> dict[str, dict[str, Any]]:
    """从 ASSET_REQUIRED_FIELDS / ASSET_FIELD_TYPES 派生 _ASSET_SPEC.required/optional。

    required 直接取 ASSET_REQUIRED_FIELDS[kind]；optional 取 ASSET_FIELD_TYPES[kind] 字段全集
    减去 key_field 与 required。optional 顺序遵循 ASSET_FIELD_TYPES 的 dict 插入顺序。
    """
    spec: dict[str, dict[str, Any]] = {}
    for kind, meta in _ASSET_KIND_META.items():
        required = ASSET_REQUIRED_FIELDS[kind]
        key_field = meta["key_field"]
        all_fields = tuple(ASSET_FIELD_TYPES[kind].keys())
        required_set = set(required)
        optional = tuple(
            f for f in all_fields if f != key_field and f not in required_set
        )
        entry: dict[str, Any] = {
            "model": meta["model"],
            "key_attr": meta["key_attr"],
            "required": required,
            "optional": optional,
        }
        if "new_defaults" in meta:
            entry["new_defaults"] = meta["new_defaults"]
        spec[kind] = entry
    return spec


_ASSET_SPEC: dict[str, dict[str, Any]] = _build_asset_spec()

TARGET_KINDS = (
    *_ASSET_SPEC.keys(),
    ROLE_PACK_VERSION_KIND,
    ROLE_PACK_META_KIND,
    SYSTEM_AGENT_KIND,
)


async def _load_asset(
    session: AsyncSession, target_kind: str, target_code: str
) -> Any | None:
    if target_kind == SYSTEM_AGENT_KIND:
        return await _load_active_system_agent(session, target_code)
    spec = _ASSET_SPEC.get(target_kind)
    if spec is None:
        return None
    model = spec["model"]
    key_col = getattr(model, spec["key_attr"])
    return (
        await session.execute(select(model).where(key_col == target_code))
    ).scalar_one_or_none()


async def _load_role_pack(session: AsyncSession, role_code: str) -> RolePack | None:
    return (
        await session.execute(select(RolePack).where(RolePack.code == role_code))
    ).scalar_one_or_none()


async def _load_active_system_agent(
    session: AsyncSession, name: str
) -> SystemAgent | None:
    """system_agent 取同 name 下唯一 active 行；没有 active 时返回 None（视为"新 agent"）。"""
    return (
        await session.execute(
            select(SystemAgent).where(
                SystemAgent.name == name, SystemAgent.status == "active"
            )
        )
    ).scalar_one_or_none()


def _serialize_asset(target_kind: str, row: Any) -> dict[str, Any]:
    if target_kind == "table_doc":
        return {
            "table_name": row.name,
            "schema_name": row.schema_name,
            "description": row.description,
            "sensitivity": row.sensitivity,
            "columns_json": row.columns_json,
        }
    if target_kind == SYSTEM_AGENT_KIND:
        return {
            "name": row.name,
            "version": row.version,
            "content_md": row.content_md,
            "change_summary": row.change_summary,
        }
    if target_kind == ROLE_PACK_META_KIND:
        # base_payload 给出元数据现状，方便 reviewer 比对 description 变更。
        return {"name": row.name, "description": row.description or ""}
    spec = _ASSET_SPEC[target_kind]
    fields = [spec["key_attr"], *spec["required"], *spec["optional"]]
    return {f: getattr(row, f) for f in fields}


async def create_proposal(
    session: AsyncSession,
    target_kind: str,
    target_code: str,
    kind: str,
    summary: str | None = None,
    base_payload: dict[str, Any] | None = None,
    source_material_id: int | None = None,
    commit: bool = True,
    scope_role_pack_id: int | None = None,
    *,
    created_by: str | None,
) -> ChangeProposal:
    """admin 侧直建 proposal（无 feedback 来源）。kind=update 时若 base_payload 未传，自动从现有资产取。

    scope_role_pack_id：绑定角色包运营的参与门槛（见 scope_svc）；None=不受限（超管/未绑定/内部调用）。
    created_by：提交人，必填（内部调用显式传 None）。直建提案在 draft 阶段还没有 revision，
    不在这里记就永远查不出是谁提的；而 NULL 只应来自该列引入之前的历史行。"""
    if target_kind not in TARGET_KINDS:
        raise VangoghError(
            "CP_BAD_KIND", f"target_kind={target_kind!r} 不支持", 422
        )
    if kind not in ("new", "update"):
        raise VangoghError("CP_BAD_KIND_VALUE", "kind 必须是 new|update", 422)
    if target_kind == ROLE_PACK_VERSION_KIND:
        if kind != "new":
            raise VangoghError(
                "CP_BAD_KIND_VALUE",
                "role_pack_version 提案只支持 kind=new",
                422,
            )
        role = await _load_role_pack(session, target_code)
        if role is None:
            raise VangoghError(
                "ROLE_PACK_NOT_FOUND", f"角色包 {target_code} 不存在", 404
            )
        asset = None
    elif target_kind == ROLE_PACK_META_KIND:
        if kind != "update":
            raise VangoghError(
                "CP_BAD_KIND_VALUE",
                "role_pack_meta 提案只支持 kind=update（角色包元数据通过 POST /role-packs 创建，不走提案）",
                422,
            )
        asset = await _load_role_pack(session, target_code)
        if asset is None:
            raise VangoghError(
                "ROLE_PACK_NOT_FOUND", f"角色包 {target_code} 不存在", 404
            )
    else:
        asset = await _load_asset(session, target_kind, target_code)
        # system_agent: kind=new 表示尚无 active 同名 agent；kind=update 表示已有 active 需要新版本。
        # 不阻塞 archived/draft 旧记录的存在；它们只是历史。
    if kind == "new" and asset is not None:
        raise VangoghError(
            "CP_TARGET_EXISTS",
            f"{target_kind} {target_code} 已存在；如要修改请用 kind=update",
            409,
        )
    if kind == "update" and asset is None:
        raise VangoghError(
            "CP_TARGET_NOT_FOUND",
            f"{target_kind} {target_code} 不存在；如要新建请用 kind=new",
            404,
        )
    # 参与门槛放在存在性校验之后：404/409 优先于 403，范围外调用方也能拿到准确的存在性错误。
    await scope_svc.ensure_can_participate(
        session,
        target_kind=target_kind,
        target_code=target_code,
        scope_role_pack_id=scope_role_pack_id,
    )
    if kind == "update" and base_payload is None and asset is not None:
        base_payload = _serialize_asset(target_kind, asset)
    proposal = ChangeProposal(
        source_feedback=None,
        source_material_id=source_material_id,
        target_kind=target_kind,
        target_code=target_code,
        kind=kind,
        summary=(summary or "")[:255] or None,
        base_payload=base_payload,
        created_by=created_by,
        status="draft",
    )
    session.add(proposal)
    await session.flush()
    if commit:
        await session.commit()
    return proposal


async def list_proposals(
    session: AsyncSession,
    status: str | list[str] | tuple[str, ...] | None = None,
    target_kind: str | None = None,
    limit: int | None = None,
    *,
    scope_role_pack_id: int | None = None,
    viewer: str | None = None,
) -> list[dict[str, Any]]:
    """scope_role_pack_id / viewer：绑定运营只看得到与本角色有关的提案（规则见
    scope_svc.is_proposal_visible）；None=全量。过滤在 limit 之后做，绑定运营拿到的
    条数可能少于 limit——现有带 limit 的调用方都是内部全量视角。"""
    stmt = select(ChangeProposal).order_by(ChangeProposal.created_at.desc())
    if status:
        if isinstance(status, str):
            stmt = stmt.where(ChangeProposal.status == status)
        else:
            stmt = stmt.where(ChangeProposal.status.in_(tuple(status)))
    if target_kind:
        stmt = stmt.where(ChangeProposal.target_kind == target_kind)
    if limit is not None:
        stmt = stmt.limit(limit)
    proposals = (await session.execute(stmt)).scalars().all()
    if scope_role_pack_id is not None:
        cache: dict[tuple[str, str], Any] = {}
        proposals = [
            p
            for p in proposals
            if await scope_svc.is_proposal_visible(
                session,
                p,
                scope_role_pack_id=scope_role_pack_id,
                actor=viewer,
                cache=cache,
            )
        ]
    if not proposals:
        return []
    ids = [p.id for p in proposals]
    # 只取列表展示需要的列，避免拉回完整 payload/rationale
    rev_rows = (
        await session.execute(
            select(
                ChangeProposalRevision.id,
                ChangeProposalRevision.proposal_id,
                ChangeProposalRevision.source,
                ChangeProposalRevision.author,
                ChangeProposalRevision.created_at,
            )
            .where(ChangeProposalRevision.proposal_id.in_(ids))
            .order_by(ChangeProposalRevision.created_at.desc())
        )
    ).all()
    counts: dict[int, int] = {}
    latest_src: dict[int, dict[str, Any]] = {}
    # 列表批量合并要据此跳过选中 candidate 修订的提案
    src_by_rev: dict[int, str] = {}
    for rv in rev_rows:
        counts[rv.proposal_id] = counts.get(rv.proposal_id, 0) + 1
        src_by_rev[rv.id] = rv.source
        latest_src.setdefault(
            rv.proposal_id,
            {"source": rv.source, "author": rv.author, "created_at": rv.created_at},
        )
    # 一次请求一次解析：把本页所有人名一并换成可读姓名，解析不中原样回落。
    names = await user_display.resolve_display_names(
        session,
        [p.created_by for p in proposals] + [p.reviewer for p in proposals],
    )
    return [
        {
            "id": p.id,
            "source_feedback": p.source_feedback,
            "source_material_id": p.source_material_id,
            "target_kind": p.target_kind,
            "target_code": p.target_code,
            "kind": p.kind,
            "summary": p.summary,
            "status": p.status,
            "created_by": p.created_by,
            "created_by_display": user_display.label(p.created_by, names),
            "reviewer": p.reviewer,
            "reviewer_display": user_display.label(p.reviewer, names),
            "merged_at": utc_iso(p.merged_at),
            "created_at": p.created_at,
            "revision_count": counts.get(p.id, 0),
            "latest_revision": latest_src.get(p.id),
            "selected_revision_id": p.selected_revision_id,
            "selected_revision_source": src_by_rev.get(p.selected_revision_id),
        }
        for p in proposals
    ]


async def get_proposal(
    session: AsyncSession,
    proposal_id: int,
    *,
    scope_role_pack_id: int | None = None,
    viewer: str | None = None,
) -> dict[str, Any]:
    proposal = await _require_proposal(session, proposal_id)
    # 范围外的提案对绑定运营等同不存在（404 防枚举，与反馈池 / 素材池口径一致）。
    if not await scope_svc.is_proposal_visible(
        session, proposal, scope_role_pack_id=scope_role_pack_id, actor=viewer
    ):
        raise VangoghError("CP_NOT_FOUND", f"proposal#{proposal_id} 不存在", 404)
    revisions = (
        await session.execute(
            select(ChangeProposalRevision)
            .where(ChangeProposalRevision.proposal_id == proposal_id)
            .order_by(ChangeProposalRevision.created_at.asc())
        )
    ).scalars().all()
    # 影响域随详情返回，供 skill / 前端在 apply 前预判是否会撞 SCOPE_DENIED。
    # 不放 can_apply 之类的 viewer 相关字段——响应保持与查看者无关，绑定信息由 /session 提供。
    affected = await scope_svc.resolve_affected_role_packs(
        session, proposal.target_kind, proposal.target_code
    )
    names = await user_display.resolve_display_names(
        session,
        [proposal.created_by, proposal.reviewer] + [r.author for r in revisions],
    )
    return {
        "id": proposal.id,
        "affected_role_packs": affected.role_packs,
        "globally_scoped": affected.globally_scoped,
        "source_feedback": proposal.source_feedback,
        "source_material_id": proposal.source_material_id,
        "target_kind": proposal.target_kind,
        "target_code": proposal.target_code,
        "kind": proposal.kind,
        "summary": proposal.summary,
        "status": proposal.status,
        "base_payload": proposal.base_payload,
        "selected_revision_id": proposal.selected_revision_id,
        "created_by": proposal.created_by,
        "created_by_display": user_display.label(proposal.created_by, names),
        "reviewer": proposal.reviewer,
        "reviewer_display": user_display.label(proposal.reviewer, names),
        "merged_at": utc_iso(proposal.merged_at),
        "created_at": proposal.created_at,
        "revisions": [
            {
                "id": r.id,
                "source": r.source,
                "author": r.author,
                "author_display": user_display.label(r.author, names),
                "payload": r.payload,
                "rationale": r.rationale,
                "model_name": r.model_name,
                "created_at": r.created_at,
            }
            for r in revisions
        ],
    }


def _validate_payload(target_kind: str, payload: dict[str, Any]) -> None:
    """校验 proposal payload。

    role_pack_version 走 ComposeVersionReq 完整校验；role_pack_meta 校验字段白名单 +
    非空；其余资产走 common 的必填字段检查。
    """
    if target_kind == ROLE_PACK_VERSION_KIND:
        if not isinstance(payload, dict):
            raise VangoghError("CP_BAD_PAYLOAD", "payload 必须是对象", 422)
        try:
            ComposeVersionReq(**payload)
        except ValidationError as e:
            missing = [
                ".".join(str(p) for p in err["loc"])
                for err in e.errors()
                if err.get("type") == "missing"
            ]
            code = "CP_PAYLOAD_MISSING_FIELD" if missing else "VALIDATION_ERROR"
            message = (
                f"payload 缺字段: {','.join(missing)}"
                if missing
                else "payload 不符合 ComposeVersionReq"
            )
            raise VangoghError(
                code,
                message,
                422,
                {"missing": missing, "target_kind": target_kind, "errors": e.errors()},
            ) from e
        return
    if target_kind == ROLE_PACK_META_KIND:
        if not isinstance(payload, dict):
            raise VangoghError("CP_BAD_PAYLOAD", "payload 必须是对象", 422)
        # 字段集与长度 / 类型由 RolePackMetaPatchReq 兜底（extra="forbid" +
        # name min/max_length），与 PATCH /role-packs/{code} 路由共用同一份 schema。
        try:
            validated = RolePackMetaPatchReq(**payload)
        except ValidationError as e:
            raise VangoghError(
                "CP_BAD_PAYLOAD",
                "role_pack_meta payload 校验失败",
                422,
                {"target_kind": target_kind, "errors": e.errors()},
            ) from e
        # Pydantic 不表达"至少一个"，这里补；与 patch_role_pack_meta 的 422 互文。
        if validated.name is None and validated.description is None:
            raise VangoghError(
                "CP_PAYLOAD_MISSING_FIELD",
                "role_pack_meta payload 至少要提供 name 或 description",
                422,
                {"missing": ["name|description"], "target_kind": target_kind},
            )
        return
    validate_asset_payload(target_kind, payload)


async def add_revision(
    session: AsyncSession,
    proposal_id: int,
    source: str,
    author: str,
    payload: dict[str, Any],
    rationale: str | None = None,
    model_name: str | None = None,
    commit: bool = True,
    scope_role_pack_id: int | None = None,
) -> ChangeProposalRevision:
    if source not in ("agent", "human"):
        raise VangoghError(
            "CP_BAD_SOURCE", "只接受 source=agent|human 的外部 revision", 422
        )
    proposal = await _require_proposal(session, proposal_id)
    if proposal.status in ("merged", "rejected"):
        raise VangoghError(
            "CP_PROPOSAL_CLOSED",
            f"proposal#{proposal_id} 状态={proposal.status}，不接受新提案",
            409,
        )
    await scope_svc.ensure_can_participate(
        session,
        target_kind=proposal.target_kind,
        target_code=proposal.target_code,
        scope_role_pack_id=scope_role_pack_id,
    )
    _validate_payload(proposal.target_kind, payload)
    revision = ChangeProposalRevision(
        proposal_id=proposal_id,
        source=source,
        author=author,
        payload=payload,
        rationale=rationale,
        model_name=model_name,
    )
    session.add(revision)
    await session.flush()
    proposal.status = "proposed"
    proposal.selected_revision_id = revision.id
    if commit:
        await session.commit()
    return revision


async def select_revision(
    session: AsyncSession,
    proposal_id: int,
    revision_id: int,
    scope_role_pack_id: int | None = None,
) -> None:
    proposal = await _require_proposal(session, proposal_id)
    revision = await _require_revision(session, proposal_id, revision_id)
    await scope_svc.ensure_can_participate(
        session,
        target_kind=proposal.target_kind,
        target_code=proposal.target_code,
        scope_role_pack_id=scope_role_pack_id,
    )
    proposal.selected_revision_id = revision.id
    await session.commit()


async def apply_proposal(
    session: AsyncSession,
    proposal_id: int,
    revision_id: int,
    reviewer: str,
    scope_role_pack_id: int | None = None,
) -> dict[str, Any]:
    proposal = await _require_proposal(session, proposal_id)
    if proposal.status == "merged":
        raise VangoghError("CP_ALREADY_MERGED", "proposal 已合并", 409)
    if proposal.status == "rejected":
        raise VangoghError("CP_REJECTED", "proposal 已拒绝", 409)
    revision = await _require_revision(session, proposal_id, revision_id)
    if revision.source == "candidate":
        raise VangoghError(
            "CP_RAW_CANDIDATE_NOT_APPLIABLE",
            "原始 candidate revision 不可直接合并，请先添加 agent/human 修订",
            422,
        )
    # 落地门槛：影响其他角色包的提案只能由全量视角运营 apply。
    await scope_svc.ensure_can_land(
        session,
        target_kind=proposal.target_kind,
        target_code=proposal.target_code,
        scope_role_pack_id=scope_role_pack_id,
        proposal=proposal,
        actor=reviewer,
    )
    _validate_payload(proposal.target_kind, revision.payload)
    if proposal.target_kind == ROLE_PACK_VERSION_KIND:
        # apply 会落一个版本草稿并整体替换该角色的 table_acl：绑定运营不得借此扩大取数范围。
        await scope_svc.ensure_table_acl_within_released(
            session,
            role_code=proposal.target_code,
            table_acl=revision.payload.get("table_acl") or [],
            scope_role_pack_id=scope_role_pack_id,
        )
    audit_payload = await _write_target(session, proposal, revision.payload)
    if warnings := await payload_warnings(session, proposal.target_kind, revision.payload):
        audit_payload["warnings"] = warnings
    proposal.status = "merged"
    proposal.selected_revision_id = revision.id
    proposal.reviewer = reviewer
    proposal.merged_at = datetime.now(UTC).replace(tzinfo=None)
    session.add(
        AuditLog(
            tool="change_proposal.apply",
            payload_hash=audit_payload.get("content_hash") or audit_payload.get("checksum"),
            ok=1,
            # details.actor 是后台动作的身份标记，audit_source 按它（以及
            # change_proposal. 前缀）判来源。此前这一行三列全空，落进 unknown 桶，
            # 审计中心显示成 "-"，也说不出是谁合的。
            details={
                "actor": reviewer,
                "proposal_id": proposal.id,
                "target_kind": proposal.target_kind,
                "target_code": proposal.target_code,
            },
        )
    )
    await session.commit()
    return audit_payload


async def reject_proposal(
    session: AsyncSession,
    proposal_id: int,
    reviewer: str,
    scope_role_pack_id: int | None = None,
) -> None:
    proposal = await _require_proposal(session, proposal_id)
    if proposal.status == "merged":
        raise VangoghError("CP_ALREADY_MERGED", "proposal 已合并，不能拒绝", 409)
    # reject 是提案的终局裁决，与 apply 同为落地门槛：不允许绑定运营处置他人角色的提案。
    await scope_svc.ensure_can_land(
        session,
        target_kind=proposal.target_kind,
        target_code=proposal.target_code,
        scope_role_pack_id=scope_role_pack_id,
        proposal=proposal,
        actor=reviewer,
    )
    proposal.status = "rejected"
    proposal.reviewer = reviewer
    await session.commit()


async def _require_proposal(
    session: AsyncSession, proposal_id: int
) -> ChangeProposal:
    proposal = (
        await session.execute(
            select(ChangeProposal).where(ChangeProposal.id == proposal_id)
        )
    ).scalar_one_or_none()
    if proposal is None:
        raise VangoghError("CP_NOT_FOUND", f"proposal#{proposal_id} 不存在", 404)
    return proposal


async def _require_revision(
    session: AsyncSession, proposal_id: int, revision_id: int
) -> ChangeProposalRevision:
    revision = (
        await session.execute(
            select(ChangeProposalRevision).where(
                ChangeProposalRevision.id == revision_id,
                ChangeProposalRevision.proposal_id == proposal_id,
            )
        )
    ).scalar_one_or_none()
    if revision is None:
        raise VangoghError(
            "CP_REVISION_NOT_FOUND",
            f"revision#{revision_id} 不属于 proposal#{proposal_id}",
            404,
        )
    return revision


async def _write_target(
    session: AsyncSession, proposal: ChangeProposal, payload: dict[str, Any]
) -> dict[str, Any]:
    if proposal.target_kind == ROLE_PACK_VERSION_KIND:
        if proposal.kind != "new":
            raise VangoghError(
                "CP_BAD_KIND_VALUE",
                "role_pack_version 提案只支持 kind=new",
                422,
            )
        req = ComposeVersionReq(**payload)
        result = await role_pack_svc.compose_version(
            session, proposal.target_code, req, commit=False
        )
        # role_pack_versions.checksum 走 "sha256:<hex>" 标签格式（71 字符），
        # 但 AuditLog.payload_hash 是 String(64)，直接塞会被 MySQL strict-mode
        # 拒收返回裸 500。对齐 _write_system_agent：audit 用裸 hex。
        tagged = result.get("checksum") or ""
        result["content_hash"] = (
            tagged.split(":", 1)[1] if tagged.startswith("sha256:") else tagged
        )
        return result
    if proposal.target_kind == "table_doc":
        return await _write_table_doc(session, payload)
    if proposal.target_kind == ROLE_PACK_META_KIND:
        return await _write_role_pack_meta(session, proposal.target_code, payload)
    if proposal.target_kind == SYSTEM_AGENT_KIND:
        return await _write_system_agent(
            session, proposal.target_code, proposal.kind, payload
        )
    code = payload.get("code") or proposal.target_code
    return await _write_normal_asset(
        session, proposal.target_kind, proposal.kind, code, payload
    )


async def _write_normal_asset(
    session: AsyncSession,
    target_kind: str,
    kind: str,
    code: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    spec = _ASSET_SPEC[target_kind]
    model = spec["model"]
    key_col = getattr(model, spec["key_attr"])
    row = (
        await session.execute(select(model).where(key_col == code))
    ).scalar_one_or_none()
    if kind == "new":
        if row is not None:
            raise VangoghError("CP_TARGET_EXISTS", f"{target_kind} {code} 已存在", 409)
        defaults = spec.get("new_defaults", {})
        init: dict[str, Any] = {spec["key_attr"]: code, "enabled": True, "content_hash": ""}
        for f in spec["required"]:
            init[f] = payload[f]
        for f in spec["optional"]:
            init[f] = payload.get(f, defaults.get(f))
        row = model(**init)
        session.add(row)
    else:
        if row is None:
            raise VangoghError("CP_TARGET_NOT_FOUND", f"{target_kind} {code} 不存在", 404)
        for f in spec["required"]:
            setattr(row, f, payload[f])
        for f in spec["optional"]:
            if f in payload:
                setattr(row, f, payload[f])
    row.content_hash = content_svc.hash_for(row)
    await session.flush()
    return {"asset_id": row.id, "content_hash": row.content_hash}


async def _write_role_pack_meta(
    session: AsyncSession,
    target_code: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """apply role_pack_meta 提案：调 role_pack_svc.patch_role_pack_meta 改 RolePack 行的
    name / description。commit=False，apply_proposal 统一收口事务。

    不合成 content_hash 占位指纹：AuditLog.payload_hash 可空，且 role_pack_meta 没有
    content-addressable 概念；与 _write_table_doc 保持一致（也不返回 content_hash）。"""
    return await role_pack_svc.patch_role_pack_meta(
        session,
        target_code,
        name=payload.get("name"),
        description=payload.get("description"),
        commit=False,
    )


async def _write_system_agent(
    session: AsyncSession,
    target_code: str,
    kind: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """apply system_agent 提案：仅创建 draft，release 仍由运营手工执行。

    - target_code 必须等于 payload.name，避免提案 target 和 payload 漂移
    - (name, version) 已存在时抛 409，逼 reviewer 显式选新版本号
    - kind=update 必须存在同 name 的 active 记录；kind=new 反之
    """
    name = payload["name"]
    if name != target_code:
        raise VangoghError(
            "CP_BAD_PAYLOAD",
            f"system_agent payload.name={name!r} 与 proposal.target_code={target_code!r} 不一致",
            422,
        )
    version = payload["version"]
    dup = (
        await session.execute(
            select(SystemAgent).where(
                SystemAgent.name == name, SystemAgent.version == version
            )
        )
    ).scalar_one_or_none()
    if dup is not None:
        raise VangoghError(
            "SYSTEM_AGENT_EXISTS",
            f"system_agent {name}:{version} 已存在（status={dup.status}），请提案换一个 version",
            409,
        )
    active = await _load_active_system_agent(session, name)
    if kind == "new" and active is not None:
        raise VangoghError(
            "CP_TARGET_EXISTS",
            f"system_agent {name} 已有 active 版本；新增请用 kind=update",
            409,
        )
    if kind == "update" and active is None:
        raise VangoghError(
            "CP_TARGET_NOT_FOUND",
            f"system_agent {name} 当前无 active；首次入库请用 kind=new",
            404,
        )
    content_md = payload["content_md"]
    raw_hex = sha256_hex(content_md)
    row = SystemAgent(
        name=name,
        version=version,
        content_md=content_md,
        checksum=f"sha256:{raw_hex}",  # system_agents.checksum 沿用 "sha256:<hex>" 标签格式
        status="draft",
        change_summary=payload.get("change_summary"),
    )
    session.add(row)
    await session.flush()
    return {
        "asset_id": row.id,
        "system_agent_id": row.id,
        "system_agent_status": "draft",
        "release_hint": (
            f"draft 已写入；需要发布请到运营后台 /admin/system-agents/{row.id} 执行 release"
        ),
        # AuditLog.payload_hash 是 String(64)，与其它资产对齐，audit 用裸 hex；
        # 真实 checksum 仍可通过 /admin/system-agents/{id} 取到带前缀的版本。
        "content_hash": raw_hex,
    }


async def _write_table_doc(
    session: AsyncSession, payload: dict[str, Any]
) -> dict[str, Any]:
    name = payload["table_name"]
    now = datetime.now(UTC).replace(tzinfo=None)
    row = (
        await session.execute(select(TablesMeta).where(TablesMeta.name == name))
    ).scalar_one_or_none()
    if row is None:
        schema_name = payload.get("schema_name")
        if not schema_name:
            raise VangoghError(
                "CP_PAYLOAD_INVALID",
                f"新建 table_doc 需要在 payload 中提供 schema_name（table={name}）",
                400,
            )
        row = TablesMeta(
            name=name,
            schema_name=schema_name,
            description=payload["description"],
            sensitivity=payload.get("sensitivity") or "internal",
            columns_json=payload.get("columns_json") or [],
            last_synced_at=now,
        )
        session.add(row)
        await session.flush()
        return {"asset_id": row.name, "content_hash": None}

    row.description = payload["description"]
    for f in ("schema_name", "sensitivity", "columns_json"):
        if f in payload:
            setattr(row, f, payload[f])
    row.last_synced_at = now
    await session.flush()
    return {"asset_id": row.name, "content_hash": None}
