"""lark_card：三态通知卡片结构（无回调交互）、候选截断、跳转按钮。"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

from vangogh.common.lark_card import build_feedback_card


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
    assert [b["text"]["content"] for b in buttons] == ["去后台处理"]
    assert buttons[0]["type"] == "primary"
    behavior = buttons[0]["behaviors"][0]
    assert behavior["type"] == "open_url"
    assert behavior["pc_url"].endswith("/admin/feedback/42")


def _all_nodes(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _all_nodes(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _all_nodes(v)


def test_pending_multi_candidate_card_is_notify_only():
    long_summary = "超" * 200
    fb = _fb(
        candidates_json=[
            {"id": f"c{i}", "category": "metric", "summary": long_summary}
            for i in range(5)
        ]
    )
    card = build_feedback_card(
        feedback=fb, role_pack_name="rp", detail_url="https://a/b", state="pending"
    )
    nodes = list(_all_nodes(card))
    # 无任何回调交互：没有 callback behavior、form、checker
    assert not any(n.get("type") == "callback" for n in nodes)
    assert not any(n.get("tag") in ("form", "checker") for n in nodes)
    assert [b["text"]["content"] for b in _buttons(card)] == ["去后台处理"]
    # 多候选同样展示摘要块（截断 + 折叠）
    block = next(
        el["content"]
        for el in card["body"]["elements"]
        if el.get("tag") == "markdown" and "候选摘要" in el["content"]
    )
    assert block.count("• [") == 3
    assert "等 5 条" in block
    assert long_summary not in block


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
