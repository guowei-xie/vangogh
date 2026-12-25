"""反馈审批共享服务：后台 web route 的唯一写入口（飞书卡片只做通知，不承载审批）。

从 admin/routes/feedback.py 抽出，收敛三件事：
- **行锁 + 幂等**：with_for_update 防多名运营并发双审；status 已非 new 时返回
  already_processed，不写库（web 端由此从「静默覆盖」变为 409）。
- **审计**：details 带 channel 字段（新写入恒为 admin_web；历史记录可能是已下线的 lark_card）。
- **卡片同步**：commit 后 fire-and-forget 把该反馈全部已发通知卡片 PATCH 成当前状态形态，
  多接收人（兜底场景）下卡片状态保持一致；失败只记日志。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import in_scope
from vangogh.admin.services import feedback_material_svc
from vangogh.common import bg_tasks, lark_client, lark_notify
from vangogh.common.errors import VangoghError
from vangogh.common.lark_card import build_feedback_card
from vangogh.common.logging import get_logger
from vangogh.common.models import AuditLog, Feedback, FeedbackLarkMessage, RolePack
from vangogh.common.timebase import now_utc as _now
from vangogh.gateway.audit import payload_hash

log = get_logger("feedback_approval")

ApprovalAction = Literal["accept", "reject"]
ApprovalChannel = Literal["admin_web"]


def _archived_reason(feedback_id: int, verb: str, reason: str | None) -> str:
    """素材归档理由：来源反馈的处置动作 + 运营填写的补充说明（忽略与退回共用一种写法）。"""
    return f"来源反馈 #{feedback_id} {verb}" + (f"：{reason}" if reason else "")


@dataclass(frozen=True)
class ApprovalOutcome:
    feedback: Feedback
    already_processed: bool
    material_id: int | None = None
    material_status: str | None = None
    material_created: bool = False


def _audit(row: Feedback, *, tool: str, rows_returned: int, details: dict[str, Any]) -> AuditLog:
    """反馈审批动作的审计行；固定字段只在这一处填。

    刻意**不写** ``token_hash``：这是运营的动作行，而 ``row.token_hash`` 是
    **反馈提交者**的。曾经写进去，于是 ``audit_source`` 把整行判成 client，
    运营每点一次采纳都混进了「用户调用量」和「活跃分析师」。提交者身份改放
    ``details``——追溯能力保留，但不参与来源判定。

    来源判定靠 ``details.actor``（调用方一直都填）与 ``feedback.`` tool 前缀，
    两条都指向 ADMIN。
    """
    enriched = dict(details)
    if row.token_hash:
        enriched.setdefault("submitter_token_hash_prefix", row.token_hash[:8])
    return AuditLog(
        token_hash=None,
        role_pack_id=row.role_pack_id,
        tool=tool,
        payload_hash=payload_hash(str(row.id)),
        tables=None,
        ok=1,
        err_code=None,
        latency_ms=None,
        rows_returned=rows_returned,
        details=enriched,
    )


def raise_if_already_processed(outcome: ApprovalOutcome) -> None:
    """已处理反馈的 409 语义归本服务所有；HTTP 入口（web route）统一调用。

    """
    if outcome.already_processed:
        raise VangoghError(
            "FEEDBACK_ALREADY_PROCESSED",
            f"反馈已被 {outcome.feedback.assignee or '他人'} 处理",
            409,
            {"status": outcome.feedback.status, "assignee": outcome.feedback.assignee},
        )


def decision_counts(feedback: Feedback) -> tuple[int, int]:
    """(采纳数, 候选总数)。无逐条明细时按整批 status 派生：accepted 全采、rejected 全忽。"""
    total = len(feedback.candidates_json or [])
    decisions = feedback.candidate_decisions_json
    if decisions:
        return sum(1 for d in decisions if d.get("decision") == "accept"), total
    return (total if feedback.status == "accepted" else 0), total


def display_candidates(feedback: Feedback) -> list[dict[str, Any]]:
    """已处理反馈的候选展示版：被采纳且带修正 / 说明的候选替换为与素材池同形的修订版。"""
    candidates = feedback.candidates_json or []
    by_index = {d.get("index"): d for d in feedback.candidate_decisions_json or []}
    out = []
    for i, cand in enumerate(candidates):
        d = by_index.get(i)
        if d and d.get("decision") == "accept":
            cand = revised_candidate(
                cand, note=d.get("note"), edits=d.get("revised"), actor=d.get("actor") or ""
            )
        else:
            cand = feedback_material_svc.strip_reviewer_keys(cand)
        out.append(cand)
    return out


def accepted_count(feedback: Feedback) -> int | None:
    """已处理反馈的采纳条数；未处理（new）没有该概念，返回 None。"""
    if feedback.status == "new":
        return None
    return decision_counts(feedback)[0]


def _validate_decisions(
    candidates: list[dict[str, Any]], decisions: list[dict[str, Any]]
) -> None:
    """强制一次性对全部候选表态：条数全覆盖、candidate_id（双方都有时）逐位一致。"""
    if len(decisions) != len(candidates):
        raise VangoghError(
            "FEEDBACK_DECISIONS_MISMATCH",
            f"决策数（{len(decisions)}）与候选数（{len(candidates)}）不一致，须逐条全覆盖",
            422,
            {"expected": len(candidates), "got": len(decisions)},
        )
    for i, (cand, dec) in enumerate(zip(candidates, decisions)):
        given = dec.get("candidate_id")
        actual = cand.get("id")
        if given and actual and str(given) != str(actual):
            raise VangoghError(
                "FEEDBACK_DECISIONS_MISMATCH",
                f"第 {i + 1} 条决策的 candidate_id（{given}）与候选（{actual}）不匹配",
                422,
                {"index": i, "given": str(given), "actual": str(actual)},
            )


# 修正后正文的长度上限；原文本身更长时以原文长度为准（否则长 SQL 模板改一行也提交不了）
REVISION_MAX_LEN = {"summary": 2000, "diff_or_new": 20000}


def _normalize_revision(index: int, cand: dict[str, Any], dec: dict[str, Any]) -> None:
    """就地把 dec 的 note / edits 规整为 note: str|None、edits: {字段: 新值}（只留真改动）。

    可改字段的白名单只在 schemas.CandidateEdits（extra=forbid）一处，这里不再重复校验。
    - 只有采纳能带修正：忽略的候选不进素材池，带了修正就是前端状态没清干净，直接 422；
    - 改成空串 422（要删内容请忽略该候选）；与原文（去首尾空白后）相同视为未改，丢弃。
    """
    note = (dec.get("note") or "").strip() or None
    raw_edits = {k: v for k, v in (dec.get("edits") or {}).items() if v is not None}
    if dec.get("decision") != "accept":
        if note or raw_edits:
            raise VangoghError(
                "FEEDBACK_REVISION_ON_REJECT",
                f"第 {index + 1} 条候选选择了忽略，不能附带修正或审批说明",
                422,
                {"index": index},
            )
        dec["note"], dec["edits"] = None, {}
        return
    edits: dict[str, str] = {}
    for field, value in raw_edits.items():
        if not value.strip():
            raise VangoghError(
                "FEEDBACK_REVISION_EMPTY",
                f"第 {index + 1} 条候选的 {field} 不能改为空；不需要这条请选择忽略",
                422,
                {"index": index, "field": field},
            )
        orig = str(cand.get(field) or "")
        limit = max(REVISION_MAX_LEN[field], len(orig))
        if len(value) > limit:
            raise VangoghError(
                "FEEDBACK_REVISION_TOO_LONG",
                f"第 {index + 1} 条候选的 {field} 超长（{len(value)} > {limit}）",
                422,
                {"index": index, "field": field, "max": limit, "got": len(value)},
            )
        if value.strip() != orig.strip():
            edits[field] = value
    dec["note"], dec["edits"] = note, edits


def revised_candidate(
    cand: dict[str, Any], *, note: str | None, edits: dict[str, str] | None, actor: str
) -> dict[str, Any]:
    """进素材池的候选：修正覆盖正文，原值收进 original，审批说明与修正人一并带上。

    下游（运营 skill / MCP get_feedback_material）以 reviewer_* 字段识别「经审批人修正」，
    无修正无说明时原样返回，素材与改造前完全一致。后台反馈详情页的已处理视图也经此合成，
    保证两处展示同一份修订版。
    """
    base = feedback_material_svc.strip_reviewer_keys(cand)
    edits = edits or {}
    if not note and not edits:
        return base
    out = {**base, **edits, "reviewer_edited": bool(edits), "reviewed_by": actor}
    if note:
        out["reviewer_note"] = note
    if edits:
        out["original"] = {k: base.get(k) for k in edits}
    return out


async def approve(
    session: AsyncSession,
    feedback_id: int,
    *,
    action: ApprovalAction,
    actor: str,
    reason: str | None,
    scope_role_pack_id: int | None,
    channel: ApprovalChannel,
) -> ApprovalOutcome:
    """整批采纳/忽略（内部标识 reject）：不写逐条明细（NULL = 全体同 status）。"""
    return await _decide(
        session,
        feedback_id,
        decisions=None,
        batch_action=action,
        actor=actor,
        reason=reason,
        scope_role_pack_id=scope_role_pack_id,
        channel=channel,
    )


async def resolve(
    session: AsyncSession,
    feedback_id: int,
    decisions: list[dict[str, Any]],
    *,
    actor: str,
    reason: str | None,
    scope_role_pack_id: int | None,
    channel: ApprovalChannel,
) -> ApprovalOutcome:
    """逐条采纳/忽略：decisions 按候选数组顺序全覆盖，每项
    {candidate_id?, decision: "accept"|"reject", reason?, note?, edits?}。
    ≥1 条采纳 → accepted 并生成仅含被采纳候选（含审批人修正）的素材；全忽略 → rejected 无素材。
    Feedback.candidates_json 始终保留提交人原稿，修正只体现在决策明细与素材里。
    """
    return await _decide(
        session,
        feedback_id,
        decisions=decisions,
        batch_action=None,
        actor=actor,
        reason=reason,
        scope_role_pack_id=scope_role_pack_id,
        channel=channel,
    )


async def _decide(
    session: AsyncSession,
    feedback_id: int,
    *,
    decisions: list[dict[str, Any]] | None,
    batch_action: ApprovalAction | None,
    actor: str,
    reason: str | None,
    scope_role_pack_id: int | None,
    channel: ApprovalChannel,
) -> ApprovalOutcome:
    """整批与逐条共用的核心：行锁 + 幂等 + 写库 + 审计 + 卡片同步只存在这一份。

    decisions 与 batch_action 恰好给定其一（decisions=None 即整批模式）。
    范围外或不存在统一 404（防枚举，见 auth.in_scope）。
    """
    assert (decisions is None) != (batch_action is None)
    row = (
        await session.execute(
            select(Feedback).where(Feedback.id == feedback_id).with_for_update()
        )
    ).scalar_one_or_none()
    if row is None or not in_scope(row.role_pack_id, scope_role_pack_id):
        raise VangoghError("FEEDBACK_NOT_FOUND", "反馈不存在", 404)

    candidates = row.candidates_json or []
    if decisions is not None:
        _validate_decisions(candidates, decisions)

    if row.status != "new":
        # rollback 会使行内已加载属性过期，调用方随后同步读 status/assignee 会在
        # async session 下触发 MissingGreenlet；先 expunge 保留已加载值（detached 只读）。
        session.expunge(row)
        await session.rollback()
        return ApprovalOutcome(feedback=row, already_processed=True)

    details: dict[str, Any] = {
        "actor": actor,
        "feedback_id": row.id,
        "reason": reason,
        "channel": channel,
    }
    accepted: list[dict[str, Any]] | None = None  # None = 整批，素材沿用全量候选
    if decisions is not None:
        accepted, rejected, entries = [], [], []
        for i, (cand, dec) in enumerate(zip(candidates, decisions)):
            # 放在已处理短路之后：重复提交先得到「已被处理」，而不是修正内容的 422
            _normalize_revision(i, cand, dec)
            if dec.get("decision") == "accept":
                accepted.append(
                    revised_candidate(cand, note=dec["note"], edits=dec["edits"], actor=actor)
                )
            else:
                rejected.append(cand)
            entry: dict[str, Any] = {
                "index": i,
                "candidate_id": cand.get("id"),
                "decision": dec.get("decision"),
                "reason": dec.get("reason"),
            }
            if dec.get("note"):
                entry["note"] = dec["note"]
            if dec.get("edits"):
                entry["revised"] = dict(dec["edits"])
            entries.append(entry)
        decided_at = _now().isoformat(timespec="seconds")
        row.candidate_decisions_json = [
            {**e, "actor": actor, "decided_at": decided_at} for e in entries
        ]
        is_accept = bool(accepted)
        tool = "feedback.resolve"
        details.update(
            # 审计只记改了哪些字段，修正全文在 candidate_decisions_json 与素材里，避免审计行膨胀
            decisions=[
                {k: v for k, v in e.items() if k != "revised"}
                | ({"revised_fields": list(e["revised"])} if "revised" in e else {})
                for e in entries
            ],
            accepted_candidate_ids=[str(c["id"]) for c in accepted if c.get("id")],
            rejected_candidate_ids=[str(c["id"]) for c in rejected if c.get("id")],
        )
    else:
        is_accept = batch_action == "accept"
        tool = f"feedback.{batch_action}"
        details["candidate_ids"] = [str(c.get("id")) for c in candidates if c.get("id")]

    row.status = "accepted" if is_accept else "rejected"
    row.assignee = actor

    material_id: int | None = None
    material_status: str | None = None
    material_created = False
    rows_returned = 0
    if is_accept:
        material, material_created = await feedback_material_svc.create_from_feedback(
            session, row, candidates=accepted
        )
        material_id = material.id
        material_status = material.status
        details["material_id"] = material.id
        details["material_created"] = material_created
        if not material_created:
            # 复用（restore 回 available 的）素材时候选已被本轮决策整体覆盖
            details["material_candidates_overwritten"] = True
        rows_returned = 1
    else:
        # 全忽时回收池中素材：素材被 restore_material 从归档恢复后会重新变回
        # available，此时源反馈可能已退回 new（历史自动起草的存量素材同理）；
        # 不归档的话「忽略」只改反馈状态、素材照旧留在池里，与前端确认框承诺的
        # 「不会进入素材池」相悖。consumed / archived 不动（已生成的提案不受
        # 影响），语义与退回重审一致。
        archived_ids = await feedback_material_svc.archive_available_by_feedback(
            session, row.id, actor=actor, reason=_archived_reason(row.id, "已忽略", reason)
        )
        details["archived_material_ids"] = archived_ids

    session.add(_audit(row, tool=tool, rows_returned=rows_returned, details=details))
    await session.commit()

    schedule_card_sync(row.id, channel=channel)
    return ApprovalOutcome(
        feedback=row,
        already_processed=False,
        material_id=material_id,
        material_status=material_status,
        material_created=material_created,
    )


@dataclass(frozen=True)
class RevertOutcome:
    feedback: Feedback
    archived_material_ids: list[int]


async def revert(
    session: AsyncSession,
    feedback_id: int,
    *,
    actor: str,
    reason: str | None,
    scope_role_pack_id: int | None,
    channel: ApprovalChannel = "admin_web",
) -> RevertOutcome:
    """退回重审：已处理反馈回到待处理，可重新采纳/忽略。

    同一事务内：自动归档该反馈的 available 素材（consumed/archived 及
    已生成的提案不动），清空逐条决策明细（上一轮决策此后只存在于历史
    审计 details 中），commit 后把已发卡片刷回待处理态。
    """
    row = (
        await session.execute(
            select(Feedback).where(Feedback.id == feedback_id).with_for_update()
        )
    ).scalar_one_or_none()
    if row is None or not in_scope(row.role_pack_id, scope_role_pack_id):
        raise VangoghError("FEEDBACK_NOT_FOUND", "反馈不存在", 404)

    if row.status == "new":
        # 同 _decide：rollback 前 expunge，防调用方读 detached 行触发 MissingGreenlet
        session.expunge(row)
        await session.rollback()
        raise VangoghError(
            "FEEDBACK_NOT_HANDLED",
            "反馈处于待处理状态，无需退回",
            409,
            {"status": "new"},
        )

    archived_ids = await feedback_material_svc.archive_available_by_feedback(
        session, feedback_id, actor=actor, reason=_archived_reason(feedback_id, "已退回", reason)
    )

    prev_status, prev_assignee = row.status, row.assignee
    row.status = "new"
    row.assignee = None
    row.candidate_decisions_json = None

    session.add(
        _audit(
            row,
            tool="feedback.revert",
            rows_returned=len(archived_ids),
            details={
                "actor": actor,
                "feedback_id": row.id,
                "reason": reason,
                "channel": channel,
                "previous_status": prev_status,
                "previous_assignee": prev_assignee,
                "archived_material_ids": archived_ids,
            },
        )
    )
    await session.commit()

    schedule_card_sync(row.id, channel=channel)
    return RevertOutcome(feedback=row, archived_material_ids=archived_ids)


async def build_status_card(session: AsyncSession, feedback: Feedback, channel: str) -> dict:
    """按反馈当前状态构建通知卡片（异步 PATCH 用）。

    new = 待处理态（退回重审后刷回，只有「去后台处理」跳转按钮）；
    其余为已处理态。卡片永远刷成当前 DB 状态对应形态，并发乱序下最终一致。
    """
    role_pack_name = None
    if feedback.role_pack_id:
        role_pack_name = (
            await session.execute(
                select(RolePack.name).where(RolePack.id == feedback.role_pack_id)
            )
        ).scalar_one_or_none()
    detail_url = lark_notify.feedback_detail_url(feedback.id)
    if feedback.status == "new":
        return build_feedback_card(
            feedback=feedback,
            role_pack_name=role_pack_name,
            detail_url=detail_url,
            state="pending",
        )
    state = "accepted" if feedback.status == "accepted" else "rejected"
    return build_feedback_card(
        feedback=feedback,
        role_pack_name=role_pack_name,
        detail_url=detail_url,
        state=state,
        handled_by=feedback.assignee,
        handled_at=None,
        channel=channel,
        # 是否展示 x/y 由卡片内部的 partial 门判定（全采/全忽的计数不产生渲染差异）
        decision_counts=decision_counts(feedback),
    )


async def sync_cards(feedback_id: int, *, channel: str) -> None:
    """把该反馈全部已发卡片 PATCH 成当前状态对应形态；失败只记日志（超 14 天窗等）。"""
    try:
        from vangogh.common.db import get_session_factory

        async with get_session_factory()() as session:
            feedback = (
                await session.execute(select(Feedback).where(Feedback.id == feedback_id))
            ).scalar_one_or_none()
            if feedback is None:
                return
            message_ids = (
                await session.execute(
                    select(FeedbackLarkMessage.message_id).where(
                        FeedbackLarkMessage.feedback_id == feedback_id
                    )
                )
            ).scalars().all()
            if not message_ids:
                return
            card = await build_status_card(session, feedback, channel)
        for message_id in message_ids:
            try:
                await lark_client.patch_card(message_id, card)
            except Exception as exc:  # noqa: BLE001
                log.warning(
                    "lark_card_sync_failed",
                    feedback_id=feedback_id,
                    message_id=message_id,
                    error=str(exc),
                )
    except Exception:  # noqa: BLE001
        log.exception("lark_card_sync_error", feedback_id=feedback_id)


def schedule_card_sync(feedback_id: int, *, channel: str) -> None:
    """fire-and-forget 卡片状态同步；推送未启用（或凭据缺失）时跳过。"""
    if not lark_notify.push_ready():
        return
    bg_tasks.spawn(sync_cards(feedback_id, channel=channel))
