"""SQLAlchemy ORM 映射，对应 PRD §8 DDL。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    Index,
    Integer,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


# ---------------- tokens ----------------
class Token(Base):
    __tablename__ = "vangogh_tokens"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    user_label: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(
        Enum("active", "revoked", "expired", name="token_status"),
        default="active",
        nullable=False,
    )
    oa_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 网关鉴权时 60s 节流写入（common/auth.authenticate），形态对齐 AdminToken /
    # DataAppApiKey；用于「闲置 token 盘点」，避免为此扫全量 audit_log。
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 首次鉴权时写入一次（SQL 侧 COALESCE，之后恒不变）。
    #
    # 「新增分析师」曲线原先靠反查 MIN(audit_log.ts) 得到，那条查询**没有时间
    # 下界**：成本随审计表历史无限增长，是唯一一个 180 天窗口守卫管不到的查询，
    # 而且要把窗口内全部活跃 token 拼成一个巨型 IN 列表。有了这一列，新增曲线
    # 退化成 tokens 小表上的一次带索引范围扫描。
    first_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        Index("ix_tokens_status", "status"),
        Index("ix_tokens_expires_at", "expires_at"),
        Index("ix_tokens_last_used_at", "last_used_at"),
        Index("ix_tokens_first_used_at", "first_used_at"),
    )


class TokenRolePack(Base):
    __tablename__ = "vangogh_token_role_packs"

    token_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    role_pack_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    granted_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    granted_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    oa_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 指派版本：非空时网关优先返回该版本 manifest，忽略 role.current_version。
    # 主键 (token_id, role_pack_id) 已保证"一个 token 在一个 role_pack 下最多 pin 一个版本"。
    pinned_version: Mapped[str | None] = mapped_column(String(32), nullable=True)

    __table_args__ = (
        PrimaryKeyConstraint("token_id", "role_pack_id"),
        Index("ix_token_role_packs_role", "role_pack_id"),
    )


# ---------------- role packs ----------------
class RolePack(Base):
    __tablename__ = "vangogh_role_packs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    current_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(
        Enum("draft", "active", "archived", name="role_pack_status"),
        default="draft",
        nullable=False,
    )


class RolePackVersion(Base):
    __tablename__ = "vangogh_role_pack_versions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    role_pack_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    checksum: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        Enum("draft", "released", name="role_pack_version_status"),
        default="draft",
        nullable=False,
    )
    change_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 首次发布或被 token pin 的时间戳；持久化"曾经发布过"语义。
    # 非空 => 编辑保存必须 fork 新版本（前端依此触发新 version 检测）。
    ever_released_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (UniqueConstraint("role_pack_id", "version", name="uq_pack_version"),)


# ---------------- content assets ----------------
# 一个 code 一份内容；disabled 仅阻断新版本 compose 引用，旧 manifest 快照不受影响。
# content_hash 由 service 在 create/update 时写入，供角色包过时检测使用。
class SqlTemplate(Base):
    __tablename__ = "vangogh_sql_templates"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    sql: Mapped[str] = mapped_column(MEDIUMTEXT, nullable=False)
    params_schema: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    owner: Mapped[str | None] = mapped_column(String(64), nullable=True)
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class MetricDef(Base):
    __tablename__ = "vangogh_metric_defs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    definition: Mapped[str] = mapped_column(Text, nullable=False)
    unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    drilldown_dims: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class SystemPromptDef(Base):
    """系统提示词资产；与角色包一对一（code = `{role_pack_code}__system_prompt`）。"""

    __tablename__ = "vangogh_system_prompts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    content: Mapped[str] = mapped_column(MEDIUMTEXT, nullable=False)
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class WorkflowDef(Base):
    """工作流资产；可被角色包按需挂载，按 `{role_pack_code}__{workflow_code}` 命名。"""

    __tablename__ = "vangogh_workflows"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    workflow_md: Mapped[str] = mapped_column(MEDIUMTEXT, nullable=False)
    contract: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class MethodDef(Base):
    __tablename__ = "vangogh_method_defs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    # 代码示例：bootstrap 时落到本地 `<role>/methods/<code>.py.tpl`，由本地 invoker
    # （`methods/run.py`）注入 params 字典后执行；不再要求 Agent 重写参数化。
    # params_schema 形态对齐 sql_template：[{name, type, description, required?}]。
    script_example: Mapped[str | None] = mapped_column(MEDIUMTEXT, nullable=True)
    script_recommended_deps: Mapped[str | None] = mapped_column(String(255), nullable=True)
    params_schema: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)


# ---------------- tables meta ----------------
class TablesMeta(Base):
    __tablename__ = "vangogh_tables_meta"

    name: Mapped[str] = mapped_column(String(128), primary_key=True)
    schema_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    columns_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    sensitivity: Mapped[str] = mapped_column(
        Enum("public", "internal", "sensitive", name="tables_sensitivity"),
        default="internal",
        nullable=False,
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # NULL = 本地 DuckDB；非空 = config.ini [data_source.<code>] 段的 code（弱引用，
    # config 才是数据源真源）。网关执行时按本列路由到本地或远程 HTTP 数据源。
    source_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # False = 已下线：后台默认不展示、网关不列出且拒绝查询。下线不删行。
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    def __init__(self, **kw: Any) -> None:
        # 列 default 只在 INSERT 时生效；构造即给值，未入库的对象（同步新建行、单测）也不是 None
        kw.setdefault("enabled", True)
        super().__init__(**kw)


# ---------------- ACL ----------------
class TableAcl(Base):
    __tablename__ = "vangogh_table_acl"

    role_pack_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    table_name: Mapped[str] = mapped_column(String(128), nullable=False)
    allowed_columns: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    row_filter_sql: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (PrimaryKeyConstraint("role_pack_id", "table_name"),)


# ---------------- data apps（对外 SQL 取数服务）----------------
# 外部系统（BI/ETL/业务工具）注册为「数据应用」，走 /api/v1/* REST 接口取数；
# 与 AI 角色包完全解耦：独立表 ACL + 模板白名单，角色包迭代不影响对外接口稳定性。
class DataApp(Base):
    __tablename__ = "vangogh_data_apps"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        Enum("active", "disabled", "archived", name="data_app_status"),
        default="active",
        nullable=False,
    )
    allow_free_sql: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # 限流留空 = 使用 [external_api] 段的全局默认值；限额为应用级（多 key 共享一个桶）
    rate_per_second: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rate_per_minute: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (Index("ix_data_apps_status", "status"),)


class DataAppApiKey(Base):
    """应用 API key；独立表以支持轮换（新旧 key 并行）与单 key 吊销。

    明文格式 ``dak_<43 字符 base64url>``，仅在创建响应中一次性返回；库中只存
    SHA256（与 Token.token_hash 同约定）。key_prefix 存明文前 12 位供运营辨识。
    """

    __tablename__ = "vangogh_data_app_api_keys"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    app_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(12), nullable=False)
    name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(
        Enum("active", "revoked", name="data_app_key_status"),
        default="active",
        nullable=False,
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (Index("ix_data_app_keys_app", "app_id"),)


class DataAppTableAcl(Base):
    """数据应用表级 ACL；与 TableAcl 同构（allowed_columns 黑名单 "!col" 语义）。"""

    __tablename__ = "vangogh_data_app_table_acl"

    app_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    table_name: Mapped[str] = mapped_column(String(128), nullable=False)
    allowed_columns: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    row_filter_sql: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (PrimaryKeyConstraint("app_id", "table_name"),)


class DataAppTemplate(Base):
    """数据应用可调用的 SQL 模板白名单；用 SqlTemplate.code 引用（code 不可变）。"""

    __tablename__ = "vangogh_data_app_templates"

    app_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    template_code: Mapped[str] = mapped_column(String(64), nullable=False)
    granted_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    __table_args__ = (PrimaryKeyConstraint("app_id", "template_code"),)


# ---------------- feedback & audit ----------------
class Feedback(Base):
    __tablename__ = "vangogh_feedback"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    role_pack_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    batch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    candidates_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    # 逐条决策明细 [{index, candidate_id, decision, actor, reason, decided_at}]；
    # 仅 resolve 通道写入，整批 accept/reject 保持 NULL（= 全体同 status）
    candidate_decisions_json: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True
    )
    session_scenario: Mapped[str | None] = mapped_column(Text, nullable=True)
    expected_outcome: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        Enum("new", "accepted", "rejected", name="feedback_status"),
        default="new",
        nullable=False,
    )
    assignee: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    __table_args__ = (
        Index("ix_feedback_status", "status"),
        Index("ix_feedback_created_at", "created_at"),
        Index("ix_feedback_batch_id", "batch_id"),
    )


class FeedbackMaterial(Base):
    """审核通过后的客户端反馈素材；供 Agent 后续整理为可复核提案。"""

    __tablename__ = "vangogh_feedback_materials"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_feedback_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    batch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    role_pack_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    candidates_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    session_scenario: Mapped[str | None] = mapped_column(Text, nullable=True)
    expected_outcome: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        Enum("available", "consumed", "archived", name="feedback_material_status"),
        default="available",
        nullable=False,
    )
    consume_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_consumed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_proposal_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    archived_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    archived_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        # 退回重审后同一反馈可多次生成素材；应用层保证至多一条 available
        Index("ix_feedback_materials_source_fb", "source_feedback_id"),
        Index("ix_feedback_materials_status", "status"),
        Index("ix_feedback_materials_created_at", "created_at"),
        Index("ix_feedback_materials_last_proposal", "last_proposal_id"),
    )


class FeedbackLarkMessage(Base):
    """新反馈飞书卡片的发送记录（一接收人一行）。

    审批完成后（web 或卡片任一通道）按 feedback_id 反查全部 message_id，
    PATCH 成已处理态，保证多接收人（兜底场景）与双通道下卡片状态一致。
    """

    __tablename__ = "vangogh_feedback_lark_messages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    feedback_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    message_id: Mapped[str] = mapped_column(String(64), nullable=False)
    receiver_open_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("message_id", name="uq_fb_lark_msg_message_id"),
        Index("ix_fb_lark_msg_feedback", "feedback_id"),
    )


class AuditLog(Base):
    __tablename__ = "vangogh_audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    role_pack_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # role_pack.code 的冗余快照：运营分析按角色出趋势时不必再 join role_packs，
    # 且工具埋点层拿到的本来就是请求里的 role_code 字符串（省一次 id 解析查询）。
    role_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tool: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tables: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    ok: Mapped[int] = mapped_column(SmallInteger, default=0)
    err_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rows_returned: Mapped[int | None] = mapped_column(Integer, nullable=True)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    ts: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    # 对外取数服务（data app）调用时非空；MCP 链路恒为 NULL。用独立列而非 details JSON，
    # 是为了按应用过滤/聚合用量时能走索引。
    data_app_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    __table_args__ = (
        Index("ix_audit_ts", "ts"),
        Index("ix_audit_role", "role_pack_id"),
        Index("ix_audit_data_app", "data_app_id", "ts"),
        # 运营分析的两条主力聚合路径：按时间窗 + 角色分桶、按时间窗数活跃用户。
        # 单列 ix_audit_ts 只能过滤不能覆盖分组键，大窗口下会退化成回表。
        Index("ix_audit_ts_role_code", "ts", "role_code"),
        Index("ix_audit_ts_token", "ts", "token_hash"),
        # 「按 token 求 MIN/MAX(ts)」没有时间下界，前导列必须是 token_hash；
        # 同时覆盖审计中心的 WHERE token_hash = ?（取代原单列 ix_audit_token）。
        Index("ix_audit_token_ts", "token_hash", "ts"),
        # 来源判定按 tool 命名空间前缀（见 common/audit_source），每条分析查询的
        # WHERE 里都带 tool LIKE；运营动作视角还要按 tool 分组。
        Index("ix_audit_ts_tool", "ts", "tool"),
    )


class ChangeProposal(Base):
    """采纳反馈后落到具体资产的一条变更项；revisions 子表收录所有候选合并内容。"""

    __tablename__ = "vangogh_change_proposals"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_feedback: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_material_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    target_kind: Mapped[str] = mapped_column(
        Enum(
            "metric",
            "method",
            "sql_template",
            "table_doc",
            "system_prompt",
            "workflow",
            "role_pack_version",
            "system_agent",
            "role_pack_meta",
            name="change_proposal_target_kind",
        ),
        nullable=False,
    )
    target_code: Mapped[str] = mapped_column(String(128), nullable=False)
    kind: Mapped[str] = mapped_column(
        Enum("new", "update", name="change_proposal_kind"),
        nullable=False,
    )
    summary: Mapped[str | None] = mapped_column(String(255), nullable=True)
    base_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(
        Enum(
            "draft", "proposed", "merged", "rejected", name="change_proposal_status"
        ),
        default="draft",
        nullable=False,
    )
    selected_revision_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewer: Mapped[str | None] = mapped_column(String(64), nullable=True)
    merged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    __table_args__ = (
        Index("ix_change_proposals_status", "status"),
        Index("ix_change_proposals_source_feedback", "source_feedback"),
        Index("ix_change_proposals_source_material", "source_material_id"),
    )


class ChangeProposalRevision(Base):
    """单个 proposal 下的合并提案修订：candidate(原稿) / agent(本地大模型) / human(运营手编)。"""

    __tablename__ = "vangogh_change_proposal_revisions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    proposal_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source: Mapped[str] = mapped_column(
        Enum("candidate", "agent", "human", name="change_proposal_revision_source"),
        nullable=False,
    )
    author: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    __table_args__ = (
        Index("ix_change_proposal_revisions_proposal", "proposal_id"),
    )


# ---------------- system agents (Chunk 13) ----------------
class SystemAgent(Base):
    """全局 Agent（如 data-collector），与角色包解耦，单点维护。

    `(name, version)` 唯一；任一时刻同 name 下最多 1 条 status='active'。
    历史版本永久保留（status='archived'），便于审计与回滚。
    """

    __tablename__ = "vangogh_system_agents"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    content_md: Mapped[str] = mapped_column(MEDIUMTEXT, nullable=False)
    checksum: Mapped[str] = mapped_column(String(72), nullable=False)
    status: Mapped[str] = mapped_column(
        Enum("draft", "active", "archived", name="system_agent_status"),
        default="draft",
        nullable=False,
    )
    change_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("name", "version", name="uq_sys_agent_name_ver"),
        Index("ix_sys_agent_name_status", "name", "status"),
    )


# ---------------- admin RBAC (Chunk 20) ----------------
# 后台账号 + 角色 + 权限码三张表。权限码本身是应用侧常量（见 common/permissions.py），
# admin_role_permissions 只存 code 字符串；超管由 config [lark].super_open_ids 指定，
# 首次扫码自动建号入本表（is_super 判定见 admin/auth.py）。
class AdminUser(Base):
    __tablename__ = "vangogh_admin_users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    # 本地账号登录的密码哈希（scrypt，见 common.passwords）；纯飞书账号为 NULL。
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    # 飞书身份映射（可选登录通道）：首次扫码按 lark_open_id 自动建号；union_id / email 便于反查与展示。
    lark_open_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lark_union_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lark_email: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # 与 status 解耦：is_super=1 时即便没绑任何角色也拥有全部权限（只略低于 config 超管）。
    is_super: Mapped[int] = mapped_column(SmallInteger, default=0, nullable=False)
    status: Mapped[str] = mapped_column(
        Enum("active", "disabled", name="admin_user_status"),
        default="active",
        nullable=False,
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        UniqueConstraint("username", name="uq_admin_users_username"),
        UniqueConstraint("lark_open_id", name="uq_admin_users_lark_open_id"),
        Index("ix_admin_users_status", "status"),
    )


# 后台 Bearer 令牌：登录会话（本地 / 飞书）+ 运营技能 PAT 共用一张表。
# 仅存 token_hash（sha256），明文不落盘（对齐 vangogh_tokens）。
# kind='session' 由登录通道签发、短期；kind='pat' 后台手动签发、长期、可撤销。
# 校验后解析回 admin_user_id → 复用该账号的 RBAC 权限（见 admin/auth.py 的 Bearer 路径）。
class AdminToken(Base):
    __tablename__ = "vangogh_admin_tokens"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    admin_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    kind: Mapped[str] = mapped_column(
        Enum("session", "pat", name="admin_token_kind"),
        nullable=False,
    )
    label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(
        Enum("active", "revoked", "expired", name="admin_token_status"),
        default="active",
        nullable=False,
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        Index("ix_admin_tokens_user", "admin_user_id"),
        Index("ix_admin_tokens_status", "status"),
        Index("ix_admin_tokens_kind", "kind"),
        Index("ix_admin_tokens_expires_at", "expires_at"),
    )


class AdminRole(Base):
    __tablename__ = "vangogh_admin_roles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (UniqueConstraint("code", name="uq_admin_roles_code"),)


class AdminRolePermission(Base):
    __tablename__ = "vangogh_admin_role_permissions"

    role_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    permission_code: Mapped[str] = mapped_column(String(64), nullable=False)

    __table_args__ = (
        PrimaryKeyConstraint("role_id", "permission_code"),
        Index("ix_admin_role_perms_perm", "permission_code"),
    )


class AdminUserRole(Base):
    __tablename__ = "vangogh_admin_user_roles"

    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    role_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    granted_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    granted_by: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        PrimaryKeyConstraint("user_id", "role_id"),
        Index("ix_admin_user_roles_role", "role_id"),
    )


# 角色包 ↔ 后台运营 1:1 绑定：被绑定的运营在后台仅可审批本角色包的反馈/素材
# （数据域判定见 admin/auth.py 的 AdminPrincipal.scoped_role_pack_id）。
# role_pack_id 单列主键 = 一个角色包只绑一人；admin_user_id 唯一约束 = 一人只绑一个角色包。
class RolePackOperator(Base):
    __tablename__ = "vangogh_role_pack_operators"

    role_pack_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    admin_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    granted_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    granted_by: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        UniqueConstraint("admin_user_id", name="uq_rpo_admin_user"),
    )


# ---------------- user preferences ----------------
# 一个 token（=一个自然人）一份 markdown 偏好；乐观锁靠 version 单调递增。
# revisions 表异步追加，保留最近 N 份用于运营后台观测与回滚。
class UserPreference(Base):
    __tablename__ = "vangogh_user_preferences"

    token_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    content: Mapped[str] = mapped_column(MEDIUMTEXT, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)
    source_client: Mapped[str] = mapped_column(
        Enum(
            "claude", "codex", "cursor", "admin", "unknown",
            name="user_pref_source_client",
        ),
        nullable=False,
        default="unknown",
    )
    sync_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class UserPreferenceRevision(Base):
    __tablename__ = "vangogh_user_preference_revisions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    token_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    content_snapshot: Mapped[str] = mapped_column(MEDIUMTEXT, nullable=False)
    source_client: Mapped[str] = mapped_column(
        Enum(
            "claude", "codex", "cursor", "admin", "unknown",
            name="user_pref_rev_source_client",
        ),
        nullable=False,
        default="unknown",
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("token_id", "version", name="uq_user_pref_rev_token_ver"),
        Index("ix_user_pref_rev_token_created", "token_id", "created_at"),
    )
