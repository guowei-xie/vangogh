"""人名展示口径：username 在展示层换成 display_name，解析不中回落原值。

飞书首登建号时邮箱缺失会把用户名回落成 lark_<open_id 尾 12 位>，运营看不出是谁；
真名一直在同一行的 display_name 上，缺的只是一次 join。存储值不动——工作台的
「我最近处理过的」用 reviewer 等值比较筛选，改存储会让它静默失效。
"""
from __future__ import annotations

from types import SimpleNamespace

from vangogh.admin.services import change_proposal_svc, user_display
from vangogh.common.models import ChangeProposal

from .fake_db import FakeResult, FakeSession


def _user(username: str, display_name: str | None):
    return SimpleNamespace(username=username, display_name=display_name)


# ---------------- resolve_display_names ----------------
async def test_resolve_returns_username_to_display_name():
    session = FakeSession(results=[FakeResult([_user("lark_aca87525fc4d", "张三")])])

    names = await user_display.resolve_display_names(session, ["lark_aca87525fc4d"])

    assert names == {"lark_aca87525fc4d": "张三"}


async def test_resolve_skips_query_when_nothing_to_look_up():
    # 全是 None / 空串时不该白发一条 IN () 查询。
    session = FakeSession()

    assert await user_display.resolve_display_names(session, [None, ""]) == {}
    assert session.statements == []


async def test_resolve_drops_rows_without_display_name():
    # display_name 空的账号解析不出姓名，留给调用方回落原始 username。
    session = FakeSession(results=[FakeResult([_user("ops", "")])])

    assert await user_display.resolve_display_names(session, ["ops"]) == {}


# ---------------- label ----------------
def test_label_falls_back_to_raw_value():
    names = {"lark_aca87525fc4d": "张三"}

    assert user_display.label("lark_aca87525fc4d", names) == "张三"
    # MCP 客户端自报的 agent 标签不是后台账号，join 不中是常态而非异常。
    assert user_display.label("data-collector", names) == "data-collector"
    assert user_display.label(None, names) is None


# ---------------- 接入提案序列化 ----------------
async def test_list_proposals_exposes_display_without_touching_stored_value():
    proposal = ChangeProposal(
        id=1,
        target_kind="metric",
        target_code="mq_x",
        kind="update",
        status="merged",
        created_by="lark_aca87525fc4d",
        reviewer="data-collector",
    )
    session = FakeSession(
        results=[
            FakeResult([proposal]),  # 提案
            FakeResult([]),  # 修订
            FakeResult([_user("lark_aca87525fc4d", "张三")]),  # 人名
        ]
    )

    rows = await change_proposal_svc.list_proposals(session)

    assert rows[0]["created_by_display"] == "张三"
    assert rows[0]["reviewer_display"] == "data-collector"
    # 原始值原样保留：工作台的等值筛选靠它。
    assert rows[0]["created_by"] == "lark_aca87525fc4d"
    assert rows[0]["reviewer"] == "data-collector"
