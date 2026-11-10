"""来源分流口径的判定矩阵。

守两件事：
1. 两种投影（classify / sa_conds）对同一行给出一致的归属；
2. 四类来源互斥且并集为全表——曾经 ADMIN 与 UNKNOWN 在 SQL 侧合成一批，
   分析层因此只有三类，与审计中心的四类分叉。

判定顺序的回归重点在 ``feedback.*``：那些行带着**反馈提交者**的 token_hash，
旧顺序把它们判成 client，运营的审批动作混进了「用户调用量」。
"""
from __future__ import annotations

import pytest

from vangogh.common.audit_source import (
    ADMIN_TOOL_PREFIXES,
    is_admin_tool,
    CallSource,
    classify,
    sa_conds,
)

# (说明, data_app_id, token_hash, actor, tool) -> 期望来源
_MATRIX = [
    ("客户端取数", None, "h" * 64, None, "run_query", CallSource.CLIENT),
    ("客户端元数据调用", None, "h" * 64, None, "list_tables", CallSource.CLIENT),
    ("客户端提交反馈", None, "h" * 64, "someone", "submit_feedback", CallSource.CLIENT),
    ("对外应用取数", 7, "k" * 64, None, "api.query", CallSource.DATA_APP),
    ("对外应用跑模板", 7, "k" * 64, None, "api.run_template", CallSource.DATA_APP),
    ("后台试跑（无 token）", 7, None, "alice", "admin.data_app.dry_run", CallSource.DATA_APP),
    # 以下五条是本次修复的核心：它们此前分别落在 client / unknown
    ("反馈采纳（带提交者 token）", None, "h" * 64, "alice", "feedback.accept", CallSource.ADMIN),
    ("反馈退回", None, "h" * 64, "alice", "feedback.revert", CallSource.ADMIN),
    ("提案合入（三列曾全空）", None, None, None, "change_proposal.apply", CallSource.ADMIN),
    ("角色包绑定运营", None, None, "alice", "role_pack.operator_bind", CallSource.ADMIN),
    # plugin_build 不再产生新行（后台「重新构建」已撤），这一条守的是库里的历史行
    ("插件打包（历史行）", None, None, "alice", "plugin_build", CallSource.ADMIN),
    ("后台 duckdb 查询", None, None, "alice", "admin.duckdb.query", CallSource.ADMIN),
    ("无从判定", None, None, None, "mystery_tool", CallSource.UNKNOWN),
]


@pytest.mark.parametrize("label,app_id,token,actor,tool,expected", _MATRIX)
def test_classify_matrix(label, app_id, token, actor, tool, expected):
    got = classify(data_app_id=app_id, token_hash=token, actor=actor, tool=tool)
    assert got is expected, f"{label}: 期望 {expected}，实得 {got}"


def test_submit_feedback_stays_client_despite_actor_in_details():
    """submit_feedback 的 details 里也有 actor，但它是客户端调用。

    tool 白名单优先于 actor，正是为了让这条不被误判——运营动作的 tool 都带
    命名空间前缀，客户端工具名不带。
    """
    assert classify(
        data_app_id=None, token_hash="h" * 64, actor="analyst", tool="submit_feedback"
    ) is CallSource.CLIENT


@pytest.mark.parametrize("prefix", ADMIN_TOOL_PREFIXES)
def test_every_admin_prefix_classifies_as_admin(prefix):
    """白名单里的每个前缀都必须真的判成 ADMIN（防止登记了却拼错）。"""
    assert classify(
        data_app_id=None, token_hash=None, actor=None, tool=f"{prefix}whatever"
    ) is CallSource.ADMIN


def test_sa_conds_all_returns_no_filter():
    assert sa_conds(CallSource.ALL) == []


def _compiled(source: CallSource) -> str:
    from sqlalchemy import and_
    from sqlalchemy.dialects import mysql

    return str(
        and_(*sa_conds(source)).compile(
            dialect=mysql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )


@pytest.mark.parametrize(
    "source", [CallSource.CLIENT, CallSource.DATA_APP, CallSource.ADMIN, CallSource.UNKNOWN]
)
def test_sa_conds_are_non_empty_for_each_concrete_source(source):
    assert sa_conds(source), f"{source} 必须有过滤条件，否则会退化成不过滤"


def test_admin_and_unknown_are_no_longer_merged():
    """曾经两者共用「无 token 无应用」一套条件，现在必须可分。"""
    assert _compiled(CallSource.ADMIN) != _compiled(CallSource.UNKNOWN)


def test_client_excludes_admin_tools():
    """client 条件里必须排掉运营 tool——否则 feedback.* 又会混进用户调用量。"""
    assert "NOT" in _compiled(CallSource.CLIENT)
    assert "feedback." in _compiled(CallSource.CLIENT)






def test_no_mcp_tool_name_is_mistaken_for_an_admin_action():
    """反方向门禁：注册表里的客户端工具名不得命中运营白名单。

    来源判定押在一条命名约定上——运营动作用带点号的命名空间，MCP 工具名用无点号
    的 snake_case。此前只有正方向的断言（白名单里的前缀确实判成 ADMIN），没有任何
    东西守住反方向：新增一个名字以某个白名单前缀开头的客户端工具（``plugin_build``
    没有点号，``plugin_build_status`` / ``plugin_builds`` 都很自然），那一批调用会
    被聚合层整段划进 ADMIN 桶，从「用户调用量 / 活跃分析师」里静默消失。
    """
    from vangogh.gateway.mcp_handlers import TOOL_REGISTRY

    offenders = [name for name in TOOL_REGISTRY if is_admin_tool(name)]
    assert not offenders, (
        f"这些 MCP 工具名会被判成后台运营动作，其调用将从用户口径里消失："
        f"{offenders}。改工具名，或收窄 ADMIN_TOOL_PREFIXES。"
    )
