"""提案的「提交人」口径：created_by 由服务端从已验证身份推出，与 agent_label 分离。

created_by（谁提的）与 reviewer（谁合/拒的）成对；agent_label 表示「哪个 agent
拟的稿」，只落 revision.author，客户端可自报，不能当身份用。
"""
from __future__ import annotations

from vangogh.admin.routes.change_proposals import create_change_proposal
from vangogh.admin.schemas import CreateProposalReq
from vangogh.admin.services import change_proposal_svc, feedback_material_svc
from vangogh.common.auth import TokenCtx
from vangogh.common.models import ChangeProposal
from vangogh.gateway import mcp_handlers
from vangogh.gateway.mcp_handlers import ProposeFromFeedbackMaterialReq

from .fake_db import FakeResult, FakeSession
from .test_change_proposal_scope import _metric
from .test_feedback_materials import _principal


def _ctx(user_label: str = "谢国维") -> TokenCtx:
    return TokenCtx(
        token_id=1,
        token_hash="a1b2c3d4e5f6" + "0" * 52,
        user_label=user_label,
        role_pack_ids=frozenset({1}),
    )


# ---------------- TokenCtx.actor_label ----------------
def test_actor_label_prefers_user_label_and_falls_back_to_fingerprint():
    # 签发接口没给 user_label 设 min_length，空串是唯一可达的兜底路径；
    # 显示 "token:a1b2c3d4" 至少能对回具体 token，好过把空值写进提交人。
    assert _ctx("谢国维").actor_label == "谢国维"
    assert _ctx("").actor_label == "token:a1b2c3d4"


# ---------------- create_proposal ----------------
async def test_create_proposal_records_created_by():
    session = FakeSession(results=[FakeResult([_metric()])])
    proposal = await change_proposal_svc.create_proposal(
        session, "metric", "mq_x", "update", created_by="ops-agent"
    )
    assert proposal.created_by == "ops-agent"


# ---------------- 直建端点 ----------------
async def test_direct_create_route_injects_logged_in_user(monkeypatch):
    captured = {}

    async def fake_create_proposal(*args, **kwargs):
        captured.update(kwargs)
        return ChangeProposal(id=7, status="draft")

    monkeypatch.setattr(change_proposal_svc, "create_proposal", fake_create_proposal)
    req = CreateProposalReq(target_kind="metric", target_code="mq_x", kind="update")

    await create_change_proposal(req, FakeSession(), _principal("ops-agent"))

    # 直建提案在 draft 阶段没有 revision，这里不记就永远查不出是谁提的。
    assert captured["created_by"] == "ops-agent"


# ---------------- MCP 入口 ----------------
async def test_mcp_propose_uses_token_identity_not_agent_label(monkeypatch):
    captured = {}

    async def fake_propose_from_material(*args, **kwargs):
        captured.update(kwargs)
        return {"proposal_id": 1, "revision_id": 2}

    monkeypatch.setattr(
        feedback_material_svc, "propose_from_material", fake_propose_from_material
    )
    req = ProposeFromFeedbackMaterialReq(
        material_id=11,
        target_kind="metric",
        target_code="mq_x",
        kind="update",
        payload={"name": "指标"},
        agent_label="data-collector",
    )

    await mcp_handlers.propose_from_feedback_material(FakeSession(), _ctx(), req)

    # 两者必须分离：客户端自报的标签不能冒充提交人。
    assert captured["created_by"] == "谢国维"
    assert captured["agent_label"] == "data-collector"


# ---------------- 读出 ----------------
async def test_list_exposes_created_by():
    proposal = ChangeProposal(
        id=3,
        target_kind="metric",
        target_code="mq_x",
        kind="update",
        status="draft",
        created_by="ops-agent",
    )
    session = FakeSession(
        results=[FakeResult([proposal]), FakeResult([]), FakeResult([])]
    )
    rows = await change_proposal_svc.list_proposals(session)
    assert rows[0]["created_by"] == "ops-agent"


async def test_list_exposes_selected_revision_source():
    # 列表批量合并靠它跳过「选中的是 candidate」的提案，不必逐条拉详情
    from datetime import datetime
    from types import SimpleNamespace

    def _p(pid: int, selected: int | None) -> ChangeProposal:
        return ChangeProposal(
            id=pid, target_kind="metric", target_code=f"mq_{pid}", kind="update",
            status="proposed", selected_revision_id=selected,
        )

    def _rv(rid: int, pid: int, source: str):
        return SimpleNamespace(
            id=rid, proposal_id=pid, source=source, author=None, created_at=datetime(2026, 1, 1)
        )

    session = FakeSession(
        results=[
            FakeResult([_p(1, 11), _p(2, 21), _p(3, None)]),
            FakeResult([_rv(12, 1, "agent"), _rv(11, 1, "candidate"), _rv(21, 2, "agent")]),
            FakeResult([]),
        ]
    )
    rows = await change_proposal_svc.list_proposals(session)
    got = {r["id"]: r["selected_revision_source"] for r in rows}
    assert got == {1: "candidate", 2: "agent", 3: None}
