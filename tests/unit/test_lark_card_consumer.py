"""lark_card_consumer：_handle_action 权限矩阵、幂等 toast、_dispatch 超时兜底。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from vangogh.admin.services import feedback_approval_svc
from vangogh.admin.services import lark_card_consumer as consumer
from vangogh.common.config import AppConfig
from vangogh.common.errors import VangoghError

from .fake_db import FakeResult, FakeSession, FakeSessionFactory


def _patch_cfg(monkeypatch, *, super_open_ids=()):
    cfg = AppConfig.model_validate(
        {"lark": {"super_open_ids": ",".join(super_open_ids)}}
    )
    monkeypatch.setattr(consumer, "get_config", lambda: cfg)


def _user(*, status="active", is_super=0, user_id=9, username="ops-a"):
    return SimpleNamespace(
        id=user_id, username=username, status=status, is_super=is_super
    )


def _install_session(monkeypatch, session):
    monkeypatch.setattr(
        "vangogh.common.db.get_session_factory", lambda: FakeSessionFactory(session)
    )


def _patch_svc(monkeypatch, fn_name, *, outcome=None, error=None):
    """patch 掉 approve/resolve 之一并记录调用；顺带 patch build_status_card。

    calls 记扁平元组 (feedback_id, *额外位置参数, kwargs)：
    approve → (fid, kwargs)；resolve → (fid, decisions, kwargs)。
    """
    calls = []

    async def fake(session, feedback_id, *extra_args, **kwargs):
        calls.append((feedback_id, *extra_args, kwargs))
        if error is not None:
            raise error
        return outcome

    async def fake_card(session, feedback, channel):
        return {"schema": "2.0", "fake": True}

    monkeypatch.setattr(feedback_approval_svc, fn_name, fake)
    monkeypatch.setattr(feedback_approval_svc, "build_status_card", fake_card)
    return calls


def _patch_approve(monkeypatch, *, outcome=None, error=None):
    return _patch_svc(monkeypatch, "approve", outcome=outcome, error=error)


_VALUE = {"action": "accept", "feedback_id": 5}


async def test_invalid_value_rejected(monkeypatch):
    _patch_cfg(monkeypatch)
    resp = await consumer._handle_action("ou_x", {"action": "explode"})
    assert resp["toast"]["type"] == "error"


async def test_unknown_open_id_rejected(monkeypatch):
    _patch_cfg(monkeypatch)
    _install_session(monkeypatch, FakeSession([FakeResult([])]))
    resp = await consumer._handle_action("ou_x", _VALUE)
    assert "后台账号" in resp["toast"]["content"]


async def test_disabled_user_rejected(monkeypatch):
    _patch_cfg(monkeypatch)
    _install_session(monkeypatch, FakeSession([FakeResult([_user(status="disabled")])]))
    resp = await consumer._handle_action("ou_x", _VALUE)
    assert resp["toast"]["type"] == "error"


async def test_non_super_without_write_perm_rejected(monkeypatch):
    _patch_cfg(monkeypatch)
    session = FakeSession(
        [
            FakeResult([_user()]),
            FakeResult(["feedback.read"]),  # aggregate_permissions
        ]
    )
    _install_session(monkeypatch, session)
    calls = _patch_approve(monkeypatch)
    resp = await consumer._handle_action("ou_x", _VALUE)
    assert "无审批权限" in resp["toast"]["content"]
    assert calls == []


async def test_bound_operator_scope_passed_to_approve(monkeypatch):
    _patch_cfg(monkeypatch)
    fb = SimpleNamespace(
        id=5,
        status="accepted",
        assignee="ops-a",
        candidates_json=[{"id": "c1"}],
        candidate_decisions_json=None,
    )
    outcome = SimpleNamespace(already_processed=False, feedback=fb)
    session = FakeSession(
        [
            FakeResult([_user()]),
            FakeResult(["feedback.write"]),  # aggregate_permissions
            FakeResult([7]),                 # RolePackOperator 绑定
        ]
    )
    _install_session(monkeypatch, session)
    calls = _patch_approve(monkeypatch, outcome=outcome)

    resp = await consumer._handle_action("ou_x", _VALUE)

    assert resp["toast"]["type"] == "success"
    assert resp["card"] == {"type": "raw", "data": {"schema": "2.0", "fake": True}}
    (fid, kwargs), = calls
    assert fid == 5
    assert kwargs["scope_role_pack_id"] == 7
    assert kwargs["channel"] == "lark_card"
    assert kwargs["actor"] == "ops-a"


async def test_super_skips_perm_and_scope(monkeypatch):
    _patch_cfg(monkeypatch, super_open_ids=["ou_root"])
    fb = SimpleNamespace(
        id=5,
        status="rejected",
        assignee="root",
        candidates_json=[{"id": "c1"}],
        candidate_decisions_json=None,
    )
    outcome = SimpleNamespace(already_processed=False, feedback=fb)
    session = FakeSession([FakeResult([_user(username="root")])])
    _install_session(monkeypatch, session)
    calls = _patch_approve(monkeypatch, outcome=outcome)

    resp = await consumer._handle_action(
        "ou_root", {"action": "reject", "feedback_id": "5"}  # 字符串 id 也接受
    )
    assert resp["toast"]["type"] == "success"
    (fid, kwargs), = calls
    assert fid == 5
    assert kwargs["scope_role_pack_id"] is None
    # 只查了 AdminUser 一次，未做权限聚合/绑定查询
    assert len(session.statements) == 1


async def test_already_processed_toast(monkeypatch):
    _patch_cfg(monkeypatch)
    fb = SimpleNamespace(id=5, status="accepted", assignee="王运营")
    outcome = SimpleNamespace(already_processed=True, feedback=fb)
    session = FakeSession(
        [FakeResult([_user(is_super=1)])]
    )
    _install_session(monkeypatch, session)
    _patch_approve(monkeypatch, outcome=outcome)

    resp = await consumer._handle_action("ou_x", _VALUE)
    assert resp["toast"]["type"] == "info"
    assert "王运营" in resp["toast"]["content"]
    assert "card" in resp


async def test_out_of_scope_maps_to_toast(monkeypatch):
    _patch_cfg(monkeypatch)
    session = FakeSession(
        [
            FakeResult([_user()]),
            FakeResult(["feedback.write"]),
            FakeResult([]),
        ]
    )
    _install_session(monkeypatch, session)
    _patch_approve(monkeypatch, error=VangoghError("FEEDBACK_NOT_FOUND", "反馈不存在", 404))

    resp = await consumer._handle_action("ou_x", _VALUE)
    assert resp["toast"]["type"] == "error"
    assert "范围" in resp["toast"]["content"]


# ---------------- resolve（逐条勾选表单回调） ----------------
_RESOLVE_VALUE = {"action": "resolve", "feedback_id": 5}


def _patch_resolve(monkeypatch, *, outcome=None, error=None):
    return _patch_svc(monkeypatch, "resolve", outcome=outcome, error=error)


async def test_resolve_action_parses_form_and_calls_resolve(monkeypatch):
    _patch_cfg(monkeypatch)
    fb = SimpleNamespace(
        id=5,
        status="accepted",
        assignee="ops-a",
        candidates_json=[{"id": f"c{i}"} for i in range(3)],
        candidate_decisions_json=[
            {"decision": "accept"},
            {"decision": "reject"},
            {"decision": "accept"},
        ],
    )
    outcome = SimpleNamespace(already_processed=False, feedback=fb)
    session = FakeSession([FakeResult([_user(is_super=1)])])
    _install_session(monkeypatch, session)
    calls = _patch_resolve(monkeypatch, outcome=outcome)

    resp = await consumer._handle_action(
        "ou_x", _RESOLVE_VALUE, {"cand_0": True, "cand_1": False, "cand_2": "true"}
    )

    assert resp["toast"]["type"] == "success"
    assert resp["toast"]["content"] == "已采纳 2/3 条"
    (fid, decisions, kwargs), = calls
    assert fid == 5
    assert [d["decision"] for d in decisions] == ["accept", "reject", "accept"]
    assert kwargs["channel"] == "lark_card"
    assert kwargs["actor"] == "ops-a"


async def test_resolve_all_reject_toast(monkeypatch):
    _patch_cfg(monkeypatch)
    fb = SimpleNamespace(
        id=5,
        status="rejected",
        assignee="ops-a",
        candidates_json=[{"id": "c0"}, {"id": "c1"}],
        candidate_decisions_json=[{"decision": "reject"}, {"decision": "reject"}],
    )
    outcome = SimpleNamespace(already_processed=False, feedback=fb)
    _install_session(monkeypatch, FakeSession([FakeResult([_user(is_super=1)])]))
    _patch_resolve(monkeypatch, outcome=outcome)

    resp = await consumer._handle_action(
        "ou_x", _RESOLVE_VALUE, {"cand_0": False, "cand_1": False}
    )
    assert resp["toast"]["content"] == "已忽略反馈 #5"


async def test_resolve_empty_form_value_error_toast(monkeypatch):
    _patch_cfg(monkeypatch)
    calls = _patch_resolve(monkeypatch)
    resp = await consumer._handle_action("ou_x", _RESOLVE_VALUE, {})
    assert resp["toast"]["type"] == "error"
    assert "勾选结果" in resp["toast"]["content"]
    assert calls == []


async def test_resolve_mismatch_maps_to_toast(monkeypatch):
    _patch_cfg(monkeypatch)
    _install_session(monkeypatch, FakeSession([FakeResult([_user(is_super=1)])]))
    _patch_resolve(
        monkeypatch,
        error=VangoghError("FEEDBACK_DECISIONS_MISMATCH", "决策数不一致", 422),
    )
    resp = await consumer._handle_action("ou_x", _RESOLVE_VALUE, {"cand_0": True})
    assert resp["toast"]["type"] == "error"
    assert "决策数不一致" in resp["toast"]["content"]


async def test_resolve_already_processed_toast(monkeypatch):
    _patch_cfg(monkeypatch)
    fb = SimpleNamespace(id=5, status="accepted", assignee="王运营")
    outcome = SimpleNamespace(already_processed=True, feedback=fb)
    _install_session(monkeypatch, FakeSession([FakeResult([_user(is_super=1)])]))
    _patch_resolve(monkeypatch, outcome=outcome)

    resp = await consumer._handle_action("ou_x", _RESOLVE_VALUE, {"cand_0": True})
    assert resp["toast"]["type"] == "info"
    assert "王运营" in resp["toast"]["content"]


# ---------------- _dispatch（WS 线程侧） ----------------
async def test_dispatch_returns_handler_result(monkeypatch):
    async def fake_handle(open_id, value, form_value=None):
        return {"toast": {"type": "success", "content": "ok"}}

    monkeypatch.setattr(consumer, "_handle_action", fake_handle)
    monkeypatch.setattr(consumer, "_MAIN_LOOP", asyncio.get_running_loop())

    resp = await asyncio.to_thread(consumer._dispatch, "ou_x", _VALUE)
    assert resp["toast"]["content"] == "ok"


async def test_dispatch_timeout_fallback(monkeypatch):
    async def slow_handle(open_id, value, form_value=None):
        await asyncio.sleep(5)

    monkeypatch.setattr(consumer, "_handle_action", slow_handle)
    monkeypatch.setattr(consumer, "_MAIN_LOOP", asyncio.get_running_loop())
    monkeypatch.setattr(consumer, "_HANDLE_TIMEOUT_SEC", 0.05)

    resp = await asyncio.to_thread(consumer._dispatch, "ou_x", _VALUE)
    assert resp["toast"]["type"] == "error"
    assert "超时" in resp["toast"]["content"]


async def test_dispatch_without_loop(monkeypatch):
    monkeypatch.setattr(consumer, "_MAIN_LOOP", None)
    resp = consumer._dispatch("ou_x", _VALUE)
    assert resp["toast"]["type"] == "error"


# ---------------- 长连接定期回收（防空闲僵死） ----------------
def test_force_reconnect_noop_when_no_conn_or_loop(monkeypatch):
    calls = []
    monkeypatch.setattr(
        consumer.asyncio, "run_coroutine_threadsafe", lambda *a, **k: calls.append(a)
    )
    # 无活动连接
    consumer._force_reconnect(SimpleNamespace(_conn=None, _disconnect=lambda: None), object())
    # 无 SDK loop
    consumer._force_reconnect(SimpleNamespace(_conn=object(), _disconnect=lambda: None), None)
    assert calls == []


def test_force_reconnect_disconnects_when_live(monkeypatch):
    calls = []
    monkeypatch.setattr(
        consumer.asyncio,
        "run_coroutine_threadsafe",
        lambda coro, loop: calls.append((coro, loop)),
    )
    loop = object()
    client = SimpleNamespace(_conn=object(), _disconnect=lambda: "CORO")
    consumer._force_reconnect(client, loop)
    assert calls == [("CORO", loop)]
