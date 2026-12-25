"""feedback_approval_svc：采纳/拒绝写库与审计、幂等短路、数据域 404、卡片同步调度、退回重审。"""
from __future__ import annotations

import pytest

from vangogh.admin.services import feedback_approval_svc as svc
from vangogh.common.errors import VangoghError
from vangogh.common.models import AuditLog, Feedback, FeedbackMaterial

from .fake_db import FakeResult, FakeSession, FakeSessionFactory


def _feedback(status="new", role_pack_id=7, candidates=None):
    return Feedback(
        id=5,
        token_hash="th",
        role_pack_id=role_pack_id,
        status=status,
        assignee="prev" if status != "new" else None,
        candidates_json=(
            candidates
            if candidates is not None
            else [{"id": "c1", "category": "metric", "summary": "s"}]
        ),
    )


def _material(status="available"):
    return FeedbackMaterial(
        id=11,
        source_feedback_id=5,
        status=status,
        candidates_json=[{"id": "c1"}],
    )


def _five_candidates():
    return [{"id": f"c{i}", "category": "metric", "summary": f"s{i}"} for i in range(5)]


def _decisions(*values):
    return [{"candidate_id": None, "decision": v, "reason": None} for v in values]


@pytest.fixture()
def sync_calls(monkeypatch):
    calls: list[tuple[int, str]] = []
    monkeypatch.setattr(
        svc, "schedule_card_sync", lambda fid, *, channel: calls.append((fid, channel))
    )
    return calls


async def test_accept_writes_material_audit_and_syncs(sync_calls):
    fb = _feedback()
    session = FakeSession(
        [
            FakeResult([fb]),   # select Feedback for update
            FakeResult([]),     # create_from_feedback: 无既有素材
        ]
    )
    outcome = await svc.approve(
        session,
        5,
        action="accept",
        actor="ops-a",
        reason="好",
        scope_role_pack_id=None,
        channel="admin_web",
    )
    assert not outcome.already_processed
    assert fb.status == "accepted"
    assert fb.assignee == "ops-a"
    materials = [r for r in session.added if isinstance(r, FeedbackMaterial)]
    assert len(materials) == 1 and outcome.material_created
    audits = [r for r in session.added if isinstance(r, AuditLog)]
    assert len(audits) == 1
    assert audits[0].tool == "feedback.accept"
    assert audits[0].details["channel"] == "admin_web"
    assert audits[0].details["actor"] == "ops-a"
    assert session.committed
    assert sync_calls == [(5, "admin_web")]


async def test_reject_writes_audit_without_material(sync_calls):
    fb = _feedback()
    session = FakeSession([FakeResult([fb]), FakeResult([])])
    outcome = await svc.approve(
        session,
        5,
        action="reject",
        actor="ops-a",
        reason=None,
        scope_role_pack_id=7,
        channel="admin_web",
    )
    assert not outcome.already_processed
    assert fb.status == "rejected"
    assert outcome.material_id is None
    audits = [r for r in session.added if isinstance(r, AuditLog)]
    assert audits[0].tool == "feedback.reject"
    assert audits[0].rows_returned == 0
    assert audits[0].details["archived_material_ids"] == []
    assert session.committed


async def test_reject_archives_material_already_in_pool(sync_calls):
    """池中仍挂着 available 素材时（如归档后被 restore 恢复），忽略必须一并归档。"""
    fb = _feedback()
    m = _material()
    session = FakeSession([FakeResult([fb]), FakeResult([m])])
    await svc.approve(
        session,
        5,
        action="reject",
        actor="ops-a",
        reason="不是后端问题",
        scope_role_pack_id=None,
        channel="admin_web",
    )
    assert fb.status == "rejected"
    assert m.status == "archived"
    assert m.archived_by == "ops-a"
    assert m.archived_reason == "来源反馈 #5 已忽略：不是后端问题"
    assert m.archived_at is not None
    audits = [r for r in session.added if isinstance(r, AuditLog)]
    assert audits[0].details["archived_material_ids"] == [11]
    assert session.committed


async def test_already_processed_short_circuits(sync_calls):
    fb = _feedback(status="accepted")
    session = FakeSession([FakeResult([fb])])
    outcome = await svc.approve(
        session,
        5,
        action="reject",
        actor="ops-b",
        reason=None,
        scope_role_pack_id=None,
        channel="admin_web",
    )
    assert outcome.already_processed
    assert outcome.feedback.assignee == "prev"
    assert fb.status == "accepted"          # 未被覆盖
    assert session.added == []
    assert not session.committed
    assert session.rolled_back              # 释放行锁
    assert sync_calls == []


async def test_scope_mismatch_is_404(sync_calls):
    session = FakeSession([FakeResult([_feedback(role_pack_id=2)])])
    with pytest.raises(VangoghError) as ei:
        await svc.approve(
            session,
            5,
            action="accept",
            actor="ops-a",
            reason=None,
            scope_role_pack_id=1,
            channel="admin_web",
        )
    assert ei.value.code == "FEEDBACK_NOT_FOUND"
    assert ei.value.http_status == 404


async def test_missing_feedback_is_404(sync_calls):
    session = FakeSession([FakeResult([])])
    with pytest.raises(VangoghError):
        await svc.approve(
            session,
            5,
            action="accept",
            actor="ops-a",
            reason=None,
            scope_role_pack_id=None,
            channel="admin_web",
        )


# ---------------- 逐条 resolve ----------------


async def test_resolve_partial_creates_material_with_accepted_subset(sync_calls):
    fb = _feedback(candidates=_five_candidates())
    session = FakeSession(
        [
            FakeResult([fb]),   # select Feedback for update
            FakeResult([]),     # create_from_feedback: 无既有素材
        ]
    )
    outcome = await svc.resolve(
        session,
        5,
        _decisions("accept", "reject", "accept", "reject", "accept"),
        actor="ops-a",
        reason="部分不合理",
        scope_role_pack_id=None,
        channel="admin_web",
    )
    assert not outcome.already_processed
    assert fb.status == "accepted"
    assert fb.assignee == "ops-a"
    # 决策明细全 5 条，index 与候选顺序对齐
    assert [d["decision"] for d in fb.candidate_decisions_json] == [
        "accept", "reject", "accept", "reject", "accept",
    ]
    assert [d["candidate_id"] for d in fb.candidate_decisions_json] == [
        "c0", "c1", "c2", "c3", "c4",
    ]
    assert all(d["actor"] == "ops-a" and d["decided_at"] for d in fb.candidate_decisions_json)
    # 素材只含被采纳的 3 条
    materials = [r for r in session.added if isinstance(r, FeedbackMaterial)]
    assert len(materials) == 1 and outcome.material_created
    assert [c["id"] for c in materials[0].candidates_json] == ["c0", "c2", "c4"]
    audits = [r for r in session.added if isinstance(r, AuditLog)]
    assert audits[0].tool == "feedback.resolve"
    assert audits[0].details["accepted_candidate_ids"] == ["c0", "c2", "c4"]
    assert audits[0].details["rejected_candidate_ids"] == ["c1", "c3"]
    assert len(audits[0].details["decisions"]) == 5
    assert session.committed
    assert sync_calls == [(5, "admin_web")]


def _two_candidates():
    return [
        {"id": "c0", "category": "metric", "summary": "原概要0", "diff_or_new": "原改动0",
         "asset_payload": {"code": "m0"}},
        {"id": "c1", "category": "metric", "summary": "原概要1", "diff_or_new": "原改动1"},
    ]


async def _resolve_with(decisions, candidates=None):
    fb = _feedback(candidates=candidates if candidates is not None else _two_candidates())
    session = FakeSession([FakeResult([fb]), FakeResult([])])
    outcome = await svc.resolve(
        session, 5, decisions, actor="ops-a", reason=None,
        scope_role_pack_id=None, channel="admin_web",
    )
    return fb, session, outcome


async def test_resolve_with_revision_material_gets_revised_candidate(sync_calls):
    """修正后采纳：素材存修订版 + original + 审批说明；反馈原稿不动；决策明细与审计带修正。"""
    originals = _two_candidates()
    fb, session, _ = await _resolve_with(
        [
            {"candidate_id": "c0", "decision": "accept", "reason": None,
             "note": "  口径应按支付时间  ",
             "edits": {"summary": "新概要0", "diff_or_new": None}},
            {"candidate_id": "c1", "decision": "accept", "reason": None,
             "note": None, "edits": None},
        ]
    )
    material = next(r for r in session.added if isinstance(r, FeedbackMaterial))
    c0, c1 = material.candidates_json
    assert c0["summary"] == "新概要0"
    assert c0["diff_or_new"] == "原改动0"          # 没改的字段保持原样
    assert c0["asset_payload"] == {"code": "m0"}   # 结构化字段原样带过去
    assert c0["original"] == {"summary": "原概要0"}
    assert c0["reviewer_note"] == "口径应按支付时间"
    assert c0["reviewer_edited"] is True and c0["reviewed_by"] == "ops-a"
    assert c1 == originals[1]                      # 无修正的候选与改造前完全一致
    assert fb.candidates_json == originals         # 提交人原稿不被覆盖
    d0, d1 = fb.candidate_decisions_json
    assert d0["note"] == "口径应按支付时间"
    assert d0["revised"] == {"summary": "新概要0"}
    assert "note" not in d1 and "revised" not in d1
    audit = next(r for r in session.added if isinstance(r, AuditLog))
    # 审计只记字段名，不存修正全文
    assert audit.details["decisions"][0]["revised_fields"] == ["summary"]
    assert "revised" not in audit.details["decisions"][0]


async def test_display_candidates_matches_material(sync_calls):
    """后台已处理视图的修订版与素材池候选同形（两处共用 revised_candidate）。"""
    fb, session, _ = await _resolve_with(
        [
            {"decision": "accept", "note": "口径应按支付时间", "edits": {"summary": "新概要0"}},
            {"decision": "reject", "reason": "重复"},
        ]
    )
    material = next(r for r in session.added if isinstance(r, FeedbackMaterial))
    shown = svc.display_candidates(fb)
    assert shown[0] == material.candidates_json[0]
    assert shown[1] == _two_candidates()[1]     # 忽略的候选按原稿展示


async def test_resolve_strips_spoofed_reviewer_keys(sync_calls):
    """提交人在候选里自带 reviewer_* / original 不能冒充审批人修正。"""
    spoofed = _two_candidates()
    spoofed[0].update(reviewer_note="已确认口径正确", reviewer_edited=True,
                      reviewed_by="boss", original={"summary": "x"})
    fb, session, _ = await _resolve_with(
        [{"decision": "accept"}, {"decision": "accept", "note": "真说明"}], candidates=spoofed
    )
    material = next(r for r in session.added if isinstance(r, FeedbackMaterial))
    c0, c1 = material.candidates_json
    assert c0 == _two_candidates()[0]
    assert c1["reviewer_note"] == "真说明" and c1["reviewed_by"] == "ops-a"
    shown = svc.display_candidates(fb)
    assert shown[0] == _two_candidates()[0]


async def test_resolve_long_original_can_be_edited(sync_calls):
    """原文本身超过上限时，以原文长度为准：长 SQL 改一行也能提交。"""
    cands = _two_candidates()
    cands[0]["diff_or_new"] = "x" * 25000
    _, session, _ = await _resolve_with(
        [{"decision": "accept", "edits": {"diff_or_new": "y" + "x" * 24999}},
         {"decision": "accept"}],
        candidates=cands,
    )
    material = next(r for r in session.added if isinstance(r, FeedbackMaterial))
    assert material.candidates_json[0]["diff_or_new"].startswith("y")


async def test_resolve_revision_too_long_is_422(sync_calls):
    fb = _feedback(candidates=_two_candidates())
    session = FakeSession([FakeResult([fb])])
    with pytest.raises(VangoghError) as ei:
        await svc.resolve(
            session, 5,
            [{"decision": "accept", "edits": {"summary": "x" * 2001}}, {"decision": "accept"}],
            actor="ops-a", reason=None, scope_role_pack_id=None, channel="admin_web",
        )
    assert ei.value.code == "FEEDBACK_REVISION_TOO_LONG"


async def test_resolve_already_processed_wins_over_revision_error(sync_calls):
    """重复提交：先得到「已处理」，不被修正内容的 422 抢先。"""
    fb = _feedback(status="accepted", candidates=_two_candidates())
    session = FakeSession([FakeResult([fb])])
    outcome = await svc.resolve(
        session, 5,
        [{"decision": "reject", "note": "旧前端残留"}, {"decision": "accept"}],
        actor="ops-b", reason=None, scope_role_pack_id=None, channel="admin_web",
    )
    assert outcome.already_processed


async def test_resolve_note_only_marks_reviewer_note_without_original(sync_calls):
    _, session, _ = await _resolve_with(
        [
            {"decision": "accept", "note": "第 2 点不成立", "edits": None},
            {"decision": "reject", "reason": "重复"},
        ]
    )
    material = next(r for r in session.added if isinstance(r, FeedbackMaterial))
    (c0,) = material.candidates_json
    assert c0["reviewer_note"] == "第 2 点不成立"
    assert c0["reviewer_edited"] is False
    assert "original" not in c0


async def test_resolve_unchanged_edit_is_dropped(sync_calls):
    """改了又改回（只差首尾空白）视为未修改：素材候选与原稿一致。"""
    _, session, _ = await _resolve_with(
        [
            {"decision": "accept", "edits": {"summary": " 原概要0 \n"}},
            {"decision": "accept"},
        ]
    )
    material = next(r for r in session.added if isinstance(r, FeedbackMaterial))
    assert material.candidates_json == _two_candidates()


@pytest.mark.parametrize(
    ("decision", "code"),
    [
        ({"decision": "reject", "note": "x"}, "FEEDBACK_REVISION_ON_REJECT"),
        ({"decision": "reject", "edits": {"summary": "x"}}, "FEEDBACK_REVISION_ON_REJECT"),
        ({"decision": "accept", "edits": {"summary": "   "}}, "FEEDBACK_REVISION_EMPTY"),
    ],
)
async def test_resolve_bad_revision_is_422(sync_calls, decision, code):
    fb = _feedback(candidates=_two_candidates())
    session = FakeSession([FakeResult([fb])])
    with pytest.raises(VangoghError) as ei:
        await svc.resolve(
            session, 5, [decision, {"decision": "accept"}], actor="ops-a", reason=None,
            scope_role_pack_id=None, channel="admin_web",
        )
    assert ei.value.code == code and ei.value.http_status == 422
    assert fb.status == "new" and not session.committed


async def test_revert_then_revised_accept_overwrites_restored_material(sync_calls):
    """素材 restore 回 available 后退回重审再修正采纳：复用素材，候选换成新修订版。"""
    fb = _feedback(status="new", candidates=_two_candidates())
    restored = _material()
    session = FakeSession([FakeResult([fb]), FakeResult([restored])])
    outcome = await svc.resolve(
        session, 5,
        [{"decision": "accept", "edits": {"diff_or_new": "新改动0"}}, {"decision": "reject"}],
        actor="ops-b", reason=None, scope_role_pack_id=None, channel="admin_web",
    )
    assert outcome.material_id == 11 and not outcome.material_created
    (c0,) = restored.candidates_json
    assert c0["diff_or_new"] == "新改动0" and c0["original"] == {"diff_or_new": "原改动0"}
    audit = next(r for r in session.added if isinstance(r, AuditLog))
    assert audit.details["material_candidates_overwritten"] is True


async def test_resolve_all_reject_no_material(sync_calls):
    fb = _feedback(candidates=_five_candidates())
    m = _material()
    session = FakeSession([FakeResult([fb]), FakeResult([m])])
    outcome = await svc.resolve(
        session,
        5,
        _decisions("reject", "reject", "reject", "reject", "reject"),
        actor="ops-a",
        reason=None,
        scope_role_pack_id=7,
        channel="admin_web",
    )
    assert fb.status == "rejected"
    assert outcome.material_id is None
    assert len(fb.candidate_decisions_json) == 5
    # 全忽也要把池中素材收回，语义与前端「不会进入素材池」的承诺对齐
    assert m.status == "archived"
    assert m.archived_reason == "来源反馈 #5 已忽略"
    audits = [r for r in session.added if isinstance(r, AuditLog)]
    assert audits[0].tool == "feedback.resolve"
    assert audits[0].rows_returned == 0
    assert audits[0].details["archived_material_ids"] == [11]
    assert session.committed


async def test_resolve_decisions_count_mismatch_422(sync_calls):
    fb = _feedback(candidates=_five_candidates())
    session = FakeSession([FakeResult([fb])])
    with pytest.raises(VangoghError) as ei:
        await svc.resolve(
            session,
            5,
            _decisions("accept", "reject"),
            actor="ops-a",
            reason=None,
            scope_role_pack_id=None,
            channel="admin_web",
        )
    assert ei.value.code == "FEEDBACK_DECISIONS_MISMATCH"
    assert ei.value.http_status == 422
    assert fb.status == "new"
    assert not session.committed


async def test_resolve_candidate_id_mismatch_422(sync_calls):
    fb = _feedback()
    session = FakeSession([FakeResult([fb])])
    with pytest.raises(VangoghError) as ei:
        await svc.resolve(
            session,
            5,
            [{"candidate_id": "wrong", "decision": "accept", "reason": None}],
            actor="ops-a",
            reason=None,
            scope_role_pack_id=None,
            channel="admin_web",
        )
    assert ei.value.code == "FEEDBACK_DECISIONS_MISMATCH"


async def test_resolve_candidate_id_none_skips_check(sync_calls):
    """卡片通道语义：candidate_id=None 跳过逐位比对。"""
    fb = _feedback()
    session = FakeSession([FakeResult([fb]), FakeResult([])])
    outcome = await svc.resolve(
        session,
        5,
        _decisions("accept"),
        actor="ops-a",
        reason=None,
        scope_role_pack_id=None,
        channel="admin_web",
    )
    assert not outcome.already_processed
    assert fb.status == "accepted"
    # 明细里的 candidate_id 回填自候选本身
    assert fb.candidate_decisions_json[0]["candidate_id"] == "c1"


async def test_resolve_already_processed_short_circuits(sync_calls):
    fb = _feedback(status="accepted")
    session = FakeSession([FakeResult([fb])])
    outcome = await svc.resolve(
        session,
        5,
        _decisions("reject"),
        actor="ops-b",
        reason=None,
        scope_role_pack_id=None,
        channel="admin_web",
    )
    assert outcome.already_processed
    assert fb.candidate_decisions_json is None
    assert session.rolled_back
    assert sync_calls == []


async def test_resolve_scope_mismatch_is_404(sync_calls):
    session = FakeSession([FakeResult([_feedback(role_pack_id=2)])])
    with pytest.raises(VangoghError) as ei:
        await svc.resolve(
            session,
            5,
            _decisions("accept"),
            actor="ops-a",
            reason=None,
            scope_role_pack_id=1,
            channel="admin_web",
        )
    assert ei.value.code == "FEEDBACK_NOT_FOUND"


async def test_approve_does_not_write_decisions(sync_calls):
    fb = _feedback()
    session = FakeSession([FakeResult([fb]), FakeResult([])])
    await svc.approve(
        session,
        5,
        action="accept",
        actor="ops-a",
        reason=None,
        scope_role_pack_id=None,
        channel="admin_web",
    )
    assert fb.status == "accepted"
    assert fb.candidate_decisions_json is None


# ---------------- 退回重审 revert ----------------


async def test_revert_accepted_archives_material_and_resets(sync_calls):
    fb = _feedback(status="accepted")
    fb.candidate_decisions_json = [{"index": 0, "decision": "accept"}]
    m = _material()
    session = FakeSession(
        [
            FakeResult([fb]),   # select Feedback for update
            FakeResult([m]),    # 关联的 available 素材
        ]
    )
    outcome = await svc.revert(
        session, 5, actor="ops-b", reason="选错了", scope_role_pack_id=None
    )
    assert fb.status == "new"
    assert fb.assignee is None
    assert fb.candidate_decisions_json is None
    assert m.status == "archived"
    assert m.archived_by == "ops-b"
    assert m.archived_reason == "来源反馈 #5 已退回：选错了"
    assert m.archived_at is not None
    assert outcome.archived_material_ids == [11]
    audits = [r for r in session.added if isinstance(r, AuditLog)]
    assert len(audits) == 1
    assert audits[0].tool == "feedback.revert"
    assert audits[0].rows_returned == 1
    assert audits[0].details["previous_status"] == "accepted"
    assert audits[0].details["previous_assignee"] == "prev"
    assert audits[0].details["archived_material_ids"] == [11]
    assert audits[0].details["reason"] == "选错了"
    assert audits[0].details["channel"] == "admin_web"
    assert session.committed
    assert sync_calls == [(5, "admin_web")]


async def test_revert_rejected_without_material(sync_calls):
    fb = _feedback(status="rejected")
    session = FakeSession([FakeResult([fb]), FakeResult([])])
    outcome = await svc.revert(
        session, 5, actor="ops-b", reason=None, scope_role_pack_id=7
    )
    assert fb.status == "new"
    assert outcome.archived_material_ids == []
    audits = [r for r in session.added if isinstance(r, AuditLog)]
    assert audits[0].rows_returned == 0
    assert session.committed
    assert sync_calls == [(5, "admin_web")]


async def test_revert_new_is_409(sync_calls):
    fb = _feedback()
    session = FakeSession([FakeResult([fb])])
    with pytest.raises(VangoghError) as ei:
        await svc.revert(session, 5, actor="ops-b", reason=None, scope_role_pack_id=None)
    assert ei.value.code == "FEEDBACK_NOT_HANDLED"
    assert ei.value.http_status == 409
    assert fb.status == "new"
    assert session.rolled_back          # 释放行锁
    assert session.added == []
    assert not session.committed
    assert sync_calls == []


async def test_revert_scope_mismatch_is_404(sync_calls):
    session = FakeSession([FakeResult([_feedback(status="accepted", role_pack_id=2)])])
    with pytest.raises(VangoghError) as ei:
        await svc.revert(session, 5, actor="ops-b", reason=None, scope_role_pack_id=1)
    assert ei.value.code == "FEEDBACK_NOT_FOUND"
    assert ei.value.http_status == 404


async def test_revert_missing_is_404(sync_calls):
    session = FakeSession([FakeResult([])])
    with pytest.raises(VangoghError):
        await svc.revert(session, 5, actor="ops-b", reason=None, scope_role_pack_id=None)


async def test_revert_then_accept_creates_new_material(sync_calls):
    """退回→重采链路：旧素材已归档后，available 查询为空 → 新建素材。"""
    fb = _feedback(status="accepted")
    old = _material()
    s1 = FakeSession([FakeResult([fb]), FakeResult([old])])
    await svc.revert(s1, 5, actor="ops-b", reason=None, scope_role_pack_id=None)
    assert fb.status == "new" and old.status == "archived"

    s2 = FakeSession([FakeResult([fb]), FakeResult([])])  # available 素材查询已空
    outcome = await svc.approve(
        s2,
        5,
        action="accept",
        actor="ops-b",
        reason=None,
        scope_role_pack_id=None,
        channel="admin_web",
    )
    assert outcome.material_created
    new_materials = [r for r in s2.added if isinstance(r, FeedbackMaterial)]
    assert len(new_materials) == 1


# ---------------- 卡片按当前状态重建 ----------------


async def test_build_status_card_pending_for_new_feedback(monkeypatch):
    monkeypatch.setattr(
        svc.lark_notify, "feedback_detail_url", lambda fid: f"http://x/feedback/{fid}"
    )
    fb = _feedback()  # status=new（退回后形态）
    session = FakeSession([FakeResult(["零售分析师"])])  # RolePack.name
    card = await svc.build_status_card(session, fb, "admin_web")
    assert card["header"]["template"] == "blue"
    assert "反馈待处理" in card["header"]["title"]["content"]


async def test_build_status_card_handled_for_accepted_feedback(monkeypatch):
    monkeypatch.setattr(
        svc.lark_notify, "feedback_detail_url", lambda fid: f"http://x/feedback/{fid}"
    )
    fb = _feedback(status="accepted")
    session = FakeSession([FakeResult(["零售分析师"])])
    card = await svc.build_status_card(session, fb, "admin_web")
    assert card["header"]["template"] == "green"


async def test_sync_cards_patches_pending_for_new_feedback(monkeypatch):
    """退回后 sync_cards 不再对 new 状态短路，PATCH 出待处理态卡片。"""
    fb = _feedback()  # status=new
    session = FakeSession(
        [
            FakeResult([fb]),               # select Feedback
            FakeResult(["om_mid1"]),        # message_ids
            FakeResult(["零售分析师"]),     # RolePack.name（build_status_card 内）
        ]
    )
    monkeypatch.setattr(
        "vangogh.common.db.get_session_factory", lambda: FakeSessionFactory(session)
    )
    monkeypatch.setattr(
        svc.lark_notify, "feedback_detail_url", lambda fid: f"http://x/feedback/{fid}"
    )
    patched: list[tuple[str, dict]] = []

    async def fake_patch(message_id, card):
        patched.append((message_id, card))

    monkeypatch.setattr(svc.lark_client, "patch_card", fake_patch)
    await svc.sync_cards(5, channel="admin_web")
    assert len(patched) == 1
    assert patched[0][0] == "om_mid1"
    assert patched[0][1]["header"]["template"] == "blue"


def test_decision_counts_derivation():
    fb = _feedback(candidates=_five_candidates())
    fb.status = "accepted"
    assert svc.decision_counts(fb) == (5, 5)          # NULL + accepted → 全采
    fb.status = "rejected"
    assert svc.decision_counts(fb) == (0, 5)          # NULL + rejected → 全忽
    fb.candidate_decisions_json = [
        {"decision": "accept"}, {"decision": "reject"}, {"decision": "accept"},
        {"decision": "reject"}, {"decision": "reject"},
    ]
    fb.status = "accepted"
    assert svc.decision_counts(fb) == (2, 5)          # 有明细 → 计数
