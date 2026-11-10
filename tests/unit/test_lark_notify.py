"""lark_notify：接收人解析矩阵、推送落表、失败静默、调度开关。"""
from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace

from vangogh.common import lark_notify
from vangogh.common.config import AppConfig
from vangogh.common.models import FeedbackLarkMessage

from .fake_db import FakeResult, FakeSession, FakeSessionFactory


def _patch_cfg(
    monkeypatch,
    *,
    enabled=True,
    fallback=(),
    app_id="cli_x",
    app_secret="s",
    admin_base_url="https://admin.example.com",
):
    cfg = AppConfig.model_validate(
        {
            "lark": {"app_id": app_id, "app_secret": app_secret},
            "lark_notify": {
                "enabled": enabled,
                "fallback_open_ids": ",".join(fallback),
                "admin_base_url": admin_base_url,
            },
        }
    )
    monkeypatch.setattr(lark_notify, "get_config", lambda: cfg)
    return cfg


def _operator(status="active", open_id="ou_op"):
    return SimpleNamespace(status=status, lark_open_id=open_id)


def _feedback(status="new", role_pack_id=7):
    return SimpleNamespace(
        id=42,
        status=status,
        role_pack_id=role_pack_id,
        user_label="ops-a",
        candidates_json=[{"category": "metric", "summary": "s"}],
        session_scenario=None,
        expected_outcome=None,
        created_at=datetime(2026, 7, 8, 10, 0),
    )


# ---------------- resolve_recipients ----------------
async def test_bound_active_operator_wins(monkeypatch):
    _patch_cfg(monkeypatch, fallback=["ou_fb"])
    session = FakeSession([FakeResult([_operator()])])
    assert await lark_notify.resolve_recipients(session, 7) == ["ou_op"]


async def test_disabled_operator_falls_back(monkeypatch):
    _patch_cfg(monkeypatch, fallback=["ou_fb", "ou_fb"])
    session = FakeSession([FakeResult([_operator(status="disabled")])])
    # 兜底并去重
    assert await lark_notify.resolve_recipients(session, 7) == ["ou_fb"]


async def test_operator_without_open_id_falls_back(monkeypatch):
    _patch_cfg(monkeypatch, fallback=["ou_fb"])
    session = FakeSession([FakeResult([_operator(open_id=None)])])
    assert await lark_notify.resolve_recipients(session, 7) == ["ou_fb"]


async def test_no_role_pack_uses_fallback_without_query(monkeypatch):
    _patch_cfg(monkeypatch, fallback=["ou_fb"])
    session = FakeSession()
    assert await lark_notify.resolve_recipients(session, None) == ["ou_fb"]
    assert session.statements == []


async def test_empty_fallback_returns_nothing(monkeypatch):
    _patch_cfg(monkeypatch, fallback=[])
    session = FakeSession([FakeResult([])])
    assert await lark_notify.resolve_recipients(session, 7) == []


# ---------------- notify_new_feedback ----------------
async def test_notify_sends_and_records_message(monkeypatch):
    _patch_cfg(monkeypatch)
    fb = _feedback()
    session = FakeSession(
        [
            FakeResult([fb]),              # load Feedback
            FakeResult([_operator()]),     # resolve operator
            FakeResult(["零售分析师"]),   # RolePack.name
        ]
    )
    monkeypatch.setattr(
        "vangogh.common.db.get_session_factory", lambda: FakeSessionFactory(session)
    )
    sent: list[tuple[str, dict]] = []

    async def fake_send(open_id, card):
        sent.append((open_id, card))
        return f"om_{len(sent)}"

    monkeypatch.setattr(lark_notify.lark_client, "send_card", fake_send)

    await lark_notify.notify_new_feedback(42)

    assert [s[0] for s in sent] == ["ou_op"]
    assert "/admin/feedback/42" in str(sent[0][1])
    rows = [r for r in session.added if isinstance(r, FeedbackLarkMessage)]
    assert len(rows) == 1
    assert (rows[0].feedback_id, rows[0].message_id, rows[0].receiver_open_id) == (
        42,
        "om_1",
        "ou_op",
    )
    assert session.committed


async def test_notify_send_failure_is_silent(monkeypatch):
    _patch_cfg(monkeypatch)
    session = FakeSession(
        [FakeResult([_feedback()]), FakeResult([_operator()]), FakeResult(["rp"])]
    )
    monkeypatch.setattr(
        "vangogh.common.db.get_session_factory", lambda: FakeSessionFactory(session)
    )

    async def fake_send(open_id, card):
        raise RuntimeError("boom")

    monkeypatch.setattr(lark_notify.lark_client, "send_card", fake_send)

    await lark_notify.notify_new_feedback(42)  # 不抛
    assert not session.committed
    assert session.added == []


async def test_notify_skips_non_new_feedback(monkeypatch):
    _patch_cfg(monkeypatch)
    session = FakeSession([FakeResult([_feedback(status="accepted")])])
    monkeypatch.setattr(
        "vangogh.common.db.get_session_factory", lambda: FakeSessionFactory(session)
    )
    called = []
    monkeypatch.setattr(
        lark_notify.lark_client,
        "send_card",
        lambda *a: called.append(a),
    )
    await lark_notify.notify_new_feedback(42)
    assert called == []


# ---------------- schedule_notify ----------------
async def test_schedule_noop_when_disabled(monkeypatch):
    _patch_cfg(monkeypatch, enabled=False)
    called = []
    monkeypatch.setattr(lark_notify, "notify_new_feedback", lambda fid: called.append(fid))
    lark_notify.schedule_notify(1)
    assert called == []


async def test_schedule_noop_without_credentials(monkeypatch):
    _patch_cfg(monkeypatch, app_id="")
    called = []
    monkeypatch.setattr(lark_notify, "notify_new_feedback", lambda fid: called.append(fid))
    lark_notify.schedule_notify(1)
    assert called == []


async def test_schedule_creates_background_task(monkeypatch):
    _patch_cfg(monkeypatch)
    done = asyncio.Event()

    async def fake_notify(fid):
        assert fid == 1
        done.set()

    monkeypatch.setattr(lark_notify, "notify_new_feedback", fake_notify)
    lark_notify.schedule_notify(1)
    await asyncio.wait_for(done.wait(), timeout=1)
