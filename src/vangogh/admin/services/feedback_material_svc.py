"""反馈素材池服务：审核通过的反馈先沉淀为素材，再由 Agent/人工生成提案。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import in_scope
from vangogh.admin.services import change_proposal_svc, user_display
from vangogh.common.errors import VangoghError
from vangogh.common.models import (
    ChangeProposal,
    Feedback,
    FeedbackMaterial,
    RolePack,
)
from vangogh.common.timebase import now_utc as _now
from vangogh.common.timebase import utc_iso

MATERIAL_STATUSES = ("available", "consumed", "archived")


def _candidate_target_kinds(candidates: list[dict[str, Any]] | None) -> list[str]:
    out: list[str] = []
    for c in candidates or []:
        if not isinstance(c, dict):
            continue
        kind = c.get("target_kind") or c.get("category")
        if kind and kind not in out:
            out.append(str(kind))
    return out


# 审批人修正的保留字段：只能由 feedback_approval_svc.revised_candidate 在采纳时写入；
# 提交侧（submit_feedback）与入素材池前一律剥掉，防止提交人伪造「经审批人修正」。
REVIEWER_KEYS = ("reviewer_edited", "reviewer_note", "reviewed_by", "original")


def strip_reviewer_keys(cand: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in cand.items() if k not in REVIEWER_KEYS}


def _reviewer_stats(candidates: list[dict[str, Any]] | None) -> tuple[int, bool]:
    """(经审批人修正正文的候选数, 是否带审批说明)；字段由 feedback_approval_svc.revised_candidate 写入。"""
    cands = [c for c in candidates or [] if isinstance(c, dict)]
    return (
        sum(1 for c in cands if c.get("reviewer_edited")),
        any(c.get("reviewer_note") for c in cands),
    )


def _is_reviewer_revised(row: FeedbackMaterial) -> bool:
    revised, has_note = _reviewer_stats(row.candidates_json)
    return revised > 0 or has_note


def _matches_target_kind(row: FeedbackMaterial, target_kind: str | None) -> bool:
    if not target_kind:
        return True
    return target_kind in _candidate_target_kinds(row.candidates_json)


def _serialize_material(
    row: FeedbackMaterial,
    rp_by_id: dict[int, tuple[str, str]] | None,
    names: dict[str, str],
) -> dict[str, Any]:
    rp = (rp_by_id or {}).get(row.role_pack_id or 0)
    revised_count, has_note = _reviewer_stats(row.candidates_json)
    return {
        "id": row.id,
        "source_feedback_id": row.source_feedback_id,
        "batch_id": row.batch_id,
        "role_pack_id": row.role_pack_id,
        "role_pack_code": rp[0] if rp else None,
        "role_pack_name": rp[1] if rp else None,
        "status": row.status,
        "candidate_count": len(row.candidates_json or []),
        "target_kinds": _candidate_target_kinds(row.candidates_json),
        # 运营 skill 扫素材池时靠这两个字段发现「经审批人修正 / 补充」的素材
        "reviewer_revised_count": revised_count,
        "has_reviewer_note": has_note,
        "session_scenario": row.session_scenario,
        "expected_outcome": row.expected_outcome,
        "consume_count": row.consume_count,
        "last_consumed_at": utc_iso(row.last_consumed_at),
        "last_proposal_id": row.last_proposal_id,
        "archived_by": row.archived_by,
        "archived_by_display": user_display.label(row.archived_by, names),
        "archived_reason": row.archived_reason,
        "archived_at": utc_iso(row.archived_at),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


async def _role_pack_lookup(
    session: AsyncSession, role_pack_ids: set[int]
) -> dict[int, tuple[str, str]]:
    if not role_pack_ids:
        return {}
    rows = (
        await session.execute(
            select(RolePack.id, RolePack.code, RolePack.name).where(
                RolePack.id.in_(role_pack_ids)
            )
        )
    ).all()
    return {rid: (code, name) for rid, code, name in rows}


async def create_from_feedback(
    session: AsyncSession,
    feedback: Feedback,
    *,
    candidates: list[dict[str, Any]] | None = None,
) -> tuple[FeedbackMaterial, bool]:
    """candidates 传逐条采纳的子集时素材只含这些候选；None 沿用整批。

    幂等语义：同一反馈至多一条 available 素材——查到即复用；只剩
    consumed/archived（退回重审后重采）则新建。

    复用分支不只是防并发（那已由 _decide 的行锁 + status 短路兜住）：素材被
    restore_material 从归档恢复回 available 后，同一反馈再次采纳就会命中它——
    勿因「调用方只剩 _decide 一个」而把这段查询删掉。
    """
    existing = (
        await session.execute(
            select(FeedbackMaterial)
            .where(
                FeedbackMaterial.source_feedback_id == feedback.id,
                FeedbackMaterial.status == "available",
            )
            .order_by(FeedbackMaterial.id.desc())
            .limit(1)
        )
    ).scalars().first()
    new_candidates = (
        candidates
        if candidates is not None
        else [strip_reviewer_keys(c) for c in feedback.candidates_json or []]
    )
    if existing is not None:
        # 命中只发生在素材被 restore 回 available 后再次采纳：本轮决策（含审批人修正）
        # 必须覆盖旧候选，否则新修正进不了素材池。
        existing.candidates_json = new_candidates
        return existing, False
    row = FeedbackMaterial(
        source_feedback_id=feedback.id,
        batch_id=feedback.batch_id,
        role_pack_id=feedback.role_pack_id,
        candidates_json=new_candidates,
        session_scenario=feedback.session_scenario,
        expected_outcome=feedback.expected_outcome,
        status="available",
        consume_count=0,
    )
    session.add(row)
    await session.flush()
    return row, True


async def list_materials(
    session: AsyncSession,
    status: str | None = None,
    target_kind: str | None = None,
    limit: int | None = None,
    scope_role_pack_id: int | None = None,
    reviewer_revised: bool | None = None,
) -> list[dict[str, Any]]:
    """reviewer_revised=True 只看经审批人修正 / 补充说明的素材，False 只看未修正的，None 不过滤。"""
    if status and status not in MATERIAL_STATUSES:
        raise VangoghError(
            "FM_BAD_STATUS",
            f"status={status!r} 不支持",
            422,
            {"allowed": list(MATERIAL_STATUSES)},
        )
    stmt = select(FeedbackMaterial).order_by(
        case((FeedbackMaterial.status == "available", 0), else_=1),
        FeedbackMaterial.updated_at.desc(),
        FeedbackMaterial.created_at.desc(),
    )
    if status:
        stmt = stmt.where(FeedbackMaterial.status == status)
    else:
        stmt = stmt.where(FeedbackMaterial.status != "archived")
    # 数据域：严格 ==，role_pack_id 为 NULL 的老素材只有全量视角可见。
    if scope_role_pack_id is not None:
        stmt = stmt.where(FeedbackMaterial.role_pack_id == scope_role_pack_id)
    rows = (await session.execute(stmt)).scalars().all()
    visible = [
        r
        for r in rows
        if _matches_target_kind(r, target_kind)
        and (reviewer_revised is None or _is_reviewer_revised(r) == reviewer_revised)
    ]
    rp_by_id = await _role_pack_lookup(
        session, {r.role_pack_id for r in visible if r.role_pack_id}
    )
    names = await user_display.resolve_display_names(
        session, [r.archived_by for r in visible]
    )
    out = [_serialize_material(r, rp_by_id, names) for r in visible]
    if limit is not None:
        out = out[:limit]
    return out


async def get_material(
    session: AsyncSession,
    material_id: int,
    scope_role_pack_id: int | None = None,
) -> dict[str, Any]:
    row = await _require_material(session, material_id, scope_role_pack_id)
    proposals = (
        await session.execute(
            select(ChangeProposal)
            .where(ChangeProposal.source_material_id == material_id)
            .order_by(ChangeProposal.created_at.desc())
        )
    ).scalars().all()
    rp_by_id = await _role_pack_lookup(
        session, {row.role_pack_id} if row.role_pack_id else set()
    )
    names = await user_display.resolve_display_names(
        session, [row.archived_by] + [p.created_by for p in proposals]
    )
    data = _serialize_material(row, rp_by_id, names)
    data["candidates"] = row.candidates_json
    data["proposals"] = [
        {
            "id": p.id,
            "target_kind": p.target_kind,
            "target_code": p.target_code,
            "kind": p.kind,
            "summary": p.summary,
            "status": p.status,
            "created_by": p.created_by,
            "created_by_display": user_display.label(p.created_by, names),
            "created_at": p.created_at,
        }
        for p in proposals
    ]
    return data


async def propose_from_material(
    session: AsyncSession,
    material_id: int,
    target_kind: str,
    target_code: str,
    kind: str,
    payload: dict[str, Any],
    agent_label: str,
    created_by: str,
    model_name: str | None = None,
    rationale: str | None = None,
    scope_role_pack_id: int | None = None,
) -> dict[str, Any]:
    """素材 → 提案。created_by 与 agent_label 是两件事，别合并：
    前者是提交人（后台登录账号 / token 背后的真人），后者是拟稿的 agent，只落 revision.author。"""
    material = await _require_material(session, material_id, scope_role_pack_id)
    if material.status == "archived":
        raise VangoghError("FM_ARCHIVED", "已归档素材不可创建提案", 409)
    # scope 透传到 create_proposal：素材虽在本角色域内，target 若命中他人共享资产仍要被参与门槛拦。
    proposal = await change_proposal_svc.create_proposal(
        session,
        target_kind=target_kind,
        target_code=target_code,
        kind=kind,
        summary=rationale,
        source_material_id=material_id,
        created_by=created_by,
        commit=False,
        scope_role_pack_id=scope_role_pack_id,
    )
    # add_revision 的参与门槛在同事务内对同一 target 重复解析纯属冗余全表扫描；
    # create_proposal 刚校验过，这里传 None 跳过。
    revision = await change_proposal_svc.add_revision(
        session,
        proposal_id=proposal.id,
        source="agent",
        author=agent_label,
        payload=payload,
        rationale=rationale,
        model_name=model_name,
        commit=False,
    )
    material.status = "consumed"
    material.consume_count = (material.consume_count or 0) + 1
    material.last_consumed_at = _now()
    material.last_proposal_id = proposal.id
    await session.commit()
    return {
        "proposal_id": proposal.id,
        "revision_id": revision.id,
        "material_status": material.status,
        "consume_count": material.consume_count,
    }


async def archive_available_by_feedback(
    session: AsyncSession,
    feedback_id: int,
    *,
    actor: str,
    reason: str | None,
) -> list[int]:
    """把该反馈的全部 available 素材归档，返回归档的素材 id 列表。

    不 commit，事务归调用方（反馈退回重审用：与反馈状态重置同一事务）；
    行锁压缩与 propose_from_material 无锁读后置 consumed 的竞态窗口。
    """
    materials = (
        await session.execute(
            select(FeedbackMaterial)
            .where(
                FeedbackMaterial.source_feedback_id == feedback_id,
                FeedbackMaterial.status == "available",
            )
            .with_for_update()
        )
    ).scalars().all()
    for m in materials:
        m.status = "archived"
        m.archived_by = actor
        m.archived_reason = reason
        m.archived_at = _now()
    return [m.id for m in materials]


async def archive_material(
    session: AsyncSession,
    material_id: int,
    actor: str,
    reason: str | None = None,
    scope_role_pack_id: int | None = None,
) -> FeedbackMaterial:
    row = await _require_material(session, material_id, scope_role_pack_id)
    row.status = "archived"
    row.archived_by = actor
    row.archived_reason = reason
    row.archived_at = _now()
    await session.commit()
    return row


async def restore_material(
    session: AsyncSession,
    material_id: int,
    scope_role_pack_id: int | None = None,
) -> FeedbackMaterial:
    row = await _require_material(session, material_id, scope_role_pack_id)
    row.status = "consumed" if (row.consume_count or 0) > 0 else "available"
    row.archived_by = None
    row.archived_reason = None
    row.archived_at = None
    await session.commit()
    return row


async def _require_material(
    session: AsyncSession,
    material_id: int,
    scope_role_pack_id: int | None = None,
) -> FeedbackMaterial:
    """载入素材并校验数据域；范围外统一 404（比较规则见 auth.in_scope）。"""
    row = (
        await session.execute(
            select(FeedbackMaterial).where(FeedbackMaterial.id == material_id)
        )
    ).scalar_one_or_none()
    if row is None or not in_scope(row.role_pack_id, scope_role_pack_id):
        raise VangoghError("FM_NOT_FOUND", f"素材#{material_id} 不存在", 404)
    return row
