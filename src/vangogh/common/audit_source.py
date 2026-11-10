"""审计行的「调用来源」分流：唯一真源。

``vangogh_audit_log`` 里混着四类行，判定规则曾经在审计中心（行级 if-else）、
运营分析（SQLAlchemy 条件）、表热度（裸 SQL 字符串）各写一份，且已经分叉——
审计中心分四类、分析层只有三类，把 ``unknown`` 静默并进了 ``admin`` 桶。

口径只此一份，三种投影从同一处派生：

- :func:`classify` —— 行级分类，给需要逐条打标签的展示层（审计中心）
- :func:`sa_conds` —— SQLAlchemy 条件，给 ORM 聚合

必须走裸 SQL 的查询（``JSON_TABLE`` 那条表热度）不从这里取片段，而是用
``analytics.scopes`` 的 ``Scope.where_sql()``——那一份投影的是**整个视角**的条件，
不只是来源。曾经从这里取过，代价是 app_id 收窄与 dry_run 排除在那条 SQL 里静默失效。

判定顺序（``tool`` 优先于 ``token_hash``，这一条是有历史原因的）
--------------------------------------------------------------
曾经的顺序是 ``data_app_id → token_hash → actor``，于是后台运营的反馈审批行
被判成了 client：``feedback_approval_svc`` 把**反馈提交者**的 token_hash 写进了
运营的**动作**行（见该模块 ``_audit`` 的注释），运营自己点的每一次采纳都被算进
了「用户调用量」和「活跃分析师」。

现在的顺序是 ``data_app_id → tool 白名单 → token_hash → actor``。关键是把 tool
白名单提到 ``token_hash`` 之前——运营动作一律有自己的 tool 命名空间，这比"有没有
token"更能说明一行是谁产生的。收益是历史行不用迁移就地归位。

``actor`` 只作兜底，**不能**越过 ``token_hash``：``submit_feedback`` 是客户端调用，
但它的 details 里同样有 actor（提交者本人），越过就会把它误判成运营动作。
"""
from __future__ import annotations

from enum import StrEnum
from typing import Any

from sqlalchemy import not_, or_

from vangogh.common.models import AuditLog

#: 后台运营动作的 tool 前缀。写审计的地方新增动作时必须在此登记，
#: 否则 ``tests/unit/test_audit_source_coverage.py`` 会红。
#:
#: 之所以前缀匹配够用：运营动作一律用带点号的命名空间（``feedback.accept``、
#: ``role_pack.operator_bind``），而 MCP 工具名一律是无点号的 snake_case
#: （``list_role_packs``、``get_role_pack``）。两个命名空间不会互相误伤。
#:
#: ``admin.data_app.dry_run`` 虽然以 ``admin.`` 开头，但它带 ``data_app_id``，
#: 会先命中 DATA_APP 规则，不受这里影响。
#:
#: ``plugin_build`` 已无写入方（2026-08 撤掉后台构建），前缀仅为库里历史行保留——
#: 删了它们会静默掉进 UNKNOWN 桶，从运营动作的全部口径里消失。
ADMIN_TOOL_PREFIXES: tuple[str, ...] = (
    "feedback.",
    "change_proposal.",
    "role_pack.",
    "plugin_build",
    "admin.",
)


class CallSource(StrEnum):
    """调用来源。``ALL`` 是查询侧的「不过滤」，不会作为某一行的分类结果。"""

    CLIENT = "client"
    DATA_APP = "data_app"
    ADMIN = "admin"
    UNKNOWN = "unknown"
    ALL = "all"


def is_admin_tool(tool: str | None) -> bool:
    """tool 名是否属于后台运营动作。"""
    return tool is not None and tool.startswith(ADMIN_TOOL_PREFIXES)


def classify(
    *,
    data_app_id: int | None,
    token_hash: str | None,
    actor: Any | None,
    tool: str | None = None,
) -> CallSource:
    """单行分类。``actor`` 取自 ``details.actor``（后台动作才有）。

    ``tool`` 与 ``actor`` 都排在 ``token_hash`` 之前，理由见模块 docstring。
    """
    if data_app_id:
        return CallSource.DATA_APP
    if is_admin_tool(tool):
        return CallSource.ADMIN
    if token_hash:
        # actor 不能越过这一步：submit_feedback 是客户端调用，但它的 details
        # 里同样有 actor（提交者本人）。谁在操作要看 tool 属于哪个命名空间，
        # 不是看 details 里有没有 actor 这个键。
        return CallSource.CLIENT
    if actor:
        return CallSource.ADMIN
    return CallSource.UNKNOWN


def _admin_tool_cond() -> Any:
    """SQL 侧的「tool 属于运营动作」。

    只用 tool 前缀，不查 ``details.actor``：JSON 提取在 180 天窗口上是纯 filter
    开销，而写入侧已修好（运营动作不再带 token_hash），历史行则全部被前缀覆盖
    （``feedback.*`` 与 ``change_proposal.apply`` 都是已知 tool）。行级 classify
    仍看 actor，展示层因此比聚合层更精确。
    """
    return or_(*[AuditLog.tool.like(f"{p}%") for p in ADMIN_TOOL_PREFIXES])


def sa_conds(source: CallSource | str) -> list[Any]:
    """聚合用的 SQLAlchemy 过滤条件。

    四类互斥且并集为全表：DATA_APP 按 ``data_app_id``；其余三类都在
    ``data_app_id IS NULL`` 之下，再按「是不是运营 tool」与「有没有 token」二分。
    ``ADMIN`` 与 ``UNKNOWN`` 不再合并——tool 白名单让它们在 SQL 侧也能分开了。
    """
    if source == CallSource.CLIENT:
        return [
            AuditLog.data_app_id.is_(None),
            AuditLog.token_hash.isnot(None),
            not_(_admin_tool_cond()),
        ]
    if source == CallSource.DATA_APP:
        return [AuditLog.data_app_id.isnot(None)]
    if source == CallSource.ADMIN:
        return [AuditLog.data_app_id.is_(None), _admin_tool_cond()]
    if source == CallSource.UNKNOWN:
        return [
            AuditLog.data_app_id.is_(None),
            AuditLog.token_hash.is_(None),
            not_(_admin_tool_cond()),
        ]
    return []
