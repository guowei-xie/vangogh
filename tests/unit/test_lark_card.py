"""lark_card：三态卡片结构、候选截断、按钮 value。"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

from vangogh.common.lark_card import build_feedback_card, parse_resolve_form_value


def _fb(**overrides):
    base = dict(
        id=42,
        user_label="ops-a",
        candidates_json=[{"category": "metric", "summary": "口径缺口"}],
        session_scenario="场景说明",
        expected_outcome="期望效果",
        created_at=datetime(2026, 7, 8, 10, 30),
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _buttons(card):
    out = []
    for el in card["body"]["elements"]:
        if el.get("tag") == "column_set":
            for col in el["columns"]:
                out.extend(e for e in col["elements"] if e.get("tag") == "button")
    return out


def test_pending_card_structure():
    card = build_feedback_card(
        feedback=_fb(),
        role_pack_name="零售分析师",
        detail_url="https://admin.example.com/admin/feedback/42",
        state="pending",
    )
    assert card["schema"] == "2.0"
    assert card["config"]["update_multi"] is True
    assert card["header"]["template"] == "blue"
    assert "#42" in card["header"]["title"]["content"]

    buttons = _buttons(card)
    labels = [b["text"]["content"] for b in buttons]
    assert labels == ["采纳", "忽略", "后台查看详情"]
    accept_behavior = buttons[0]["behaviors"][0]
    assert accept_behavior["type"] == "callback"
    assert accept_behavior["value"] == {"action": "accept", "feedback_id": 42}
    detail_behavior = buttons[2]["behaviors"][0]
    assert detail_behavior["type"] == "open_url"
    assert detail_behavior["pc_url"].endswith("/admin/feedback/42")


def test_handled_card_has_no_callback_buttons():
    card = build_feedback_card(
        feedback=_fb(),
        role_pack_name=None,
        detail_url="https://a/b",
        state="accepted",
        handled_by="王运营",
        handled_at=datetime(2026, 7, 8, 11, 0),
        channel="lark_card",
    )
    assert card["header"]["template"] == "green"
    buttons = _buttons(card)
    assert [b["text"]["content"] for b in buttons] == ["后台查看详情"]
    texts = [
        el["content"] for el in card["body"]["elements"] if el.get("tag") == "markdown"
    ]
    assert any("王运营" in t and "飞书卡片" in t for t in texts)


def test_candidates_truncation():
    # 多候选 pending 已改走 checker 表单（摘要块省略），截断逻辑用已处理态验证
    long_summary = "超" * 200
    fb = _fb(
        candidates_json=[
            {"category": "metric", "summary": long_summary} for _ in range(5)
        ]
    )
    card = build_feedback_card(
        feedback=fb, role_pack_name="rp", detail_url="https://a/b", state="accepted",
        handled_by="x", handled_at=None, channel="admin_web",
    )
    block = next(
        el["content"]
        for el in card["body"]["elements"]
        if el.get("tag") == "markdown" and "候选摘要" in el["content"]
    )
    # 只列 3 条 + 折叠行；单条被截断
    assert block.count("• [") == 3
    assert "等 5 条" in block
    assert long_summary not in block


def _form(card):
    return next(
        (el for el in card["body"]["elements"] if el.get("tag") == "form"), None
    )


def test_pending_multi_candidate_card_has_form():
    long_summary = "超" * 200
    fb = _fb(
        candidates_json=[
            {"id": f"c{i}", "category": "metric", "summary": long_summary}
            for i in range(5)
        ]
    )
    card = build_feedback_card(
        feedback=fb,
        role_pack_name="rp",
        detail_url="https://a/b",
        state="pending",
    )
    form = _form(card)
    assert form is not None and form["name"] == "fb_resolve_form"
    checkers = [el for el in form["elements"] if el.get("tag") == "checker"]
    assert [c["name"] for c in checkers] == [f"cand_{i}" for i in range(5)]
    assert all(c["checked"] is True for c in checkers)
    # checker 行文本同样截断
    assert all(long_summary not in c["text"]["content"] for c in checkers)
    # form 内提交按钮：form_action_type=submit + resolve 回调
    submit = next(
        e
        for cs in form["elements"]
        if cs.get("tag") == "column_set"
        for col in cs["columns"]
        for e in col["elements"]
        if e.get("tag") == "button"
    )
    assert submit["form_action_type"] == "submit"
    assert submit["behaviors"][0]["value"] == {"action": "resolve", "feedback_id": 42}
    # form 外：无「全部采纳」callback，保留「全部忽略」与详情跳转
    outer = [b["text"]["content"] for b in _buttons(card)]
    assert "全部忽略" in outer
    assert "采纳" not in outer
    assert any("后台处理" in t for t in outer)
    # 表单形态下摘要块省略
    assert not any(
        "候选摘要" in el.get("content", "")
        for el in card["body"]["elements"]
        if el.get("tag") == "markdown"
    )


def test_parse_resolve_form_value_orders_and_normalizes():
    decisions = parse_resolve_form_value(
        {"cand_2": "false", "cand_0": True, "cand_1": "true", "noise": 1}
    )
    assert [d["decision"] for d in decisions] == ["accept", "accept", "reject"]
    assert all(d["candidate_id"] is None and d["reason"] is None for d in decisions)


def test_parse_resolve_form_value_empty_returns_none():
    assert parse_resolve_form_value({}) is None
    assert parse_resolve_form_value({"other": True}) is None
    assert parse_resolve_form_value(None) is None


def test_pending_single_candidate_card_has_no_form():
    card = build_feedback_card(
        feedback=_fb(),
        role_pack_name="rp",
        detail_url="https://a/b",
        state="pending",
    )
    assert _form(card) is None
    assert [b["text"]["content"] for b in _buttons(card)] == ["采纳", "忽略", "后台查看详情"]


def test_handled_card_partial_summary():
    fb = _fb(
        candidates_json=[{"id": f"c{i}", "category": "metric", "summary": "s"} for i in range(5)]
    )
    card = build_feedback_card(
        feedback=fb,
        role_pack_name=None,
        detail_url="https://a/b",
        state="accepted",
        handled_by="王运营",
        handled_at=datetime(2026, 7, 9, 11, 0),
        channel="admin_web",
        decision_counts=(2, 5),
    )
    assert _form(card) is None
    assert "（2/5）" in card["header"]["title"]["content"]
    texts = [
        el["content"] for el in card["body"]["elements"] if el.get("tag") == "markdown"
    ]
    assert any("采纳 2 条 · 忽略 3 条" in t for t in texts)


def test_handled_card_full_accept_keeps_plain_title():
    card = build_feedback_card(
        feedback=_fb(),
        role_pack_name=None,
        detail_url="https://a/b",
        state="accepted",
        handled_by="x",
        handled_at=None,
        channel="admin_web",
        decision_counts=(1, 1),
    )
    assert card["header"]["title"]["content"] == "✅ 反馈 #42 已采纳"


def test_optional_context_omitted():
    fb = _fb(session_scenario=None, expected_outcome=None)
    card = build_feedback_card(
        feedback=fb, role_pack_name="rp", detail_url="https://a/b", state="rejected",
        handled_by="x", handled_at=None, channel="admin_web",
    )
    texts = [
        el["content"] for el in card["body"]["elements"] if el.get("tag") == "markdown"
    ]
    assert not any("场景" in t for t in texts)
    assert not any("期望" in t for t in texts)
