"""管理后台 Pydantic schemas。"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    field_validator,
    model_validator,
)

from vangogh.common.errors import VangoghError
from vangogh.common.sql_guard import strip_legacy_allowlist, to_deny_entry
from vangogh.common.timebase import utc_iso

# naive UTC 列（见 common/timebase）：返回时带 Z，否则前端会当本地时间读
UtcDatetime = Annotated[datetime, PlainSerializer(utc_iso, return_type=str, when_used="json")]

ROLE_PACK_VERSION_PATTERN = re.compile(r"\d{4}\.\d{2}\.\d{2}\.\d+")
"""角色包版本号格式：日期类 YYYY.MM.DD.N（N 为当天序号，1 起递增）。

约定的目的是让"哪天的快照"一眼可读，禁止 0.1.0 / 1.2.3 这种语义化版本——
RolePackVersion 是内容快照，语义化版本号无法表达"哪天合的"，也容易和
system_agent / 资产 hash 等其他语义化标识混淆。
"""


# ---------------- Token ----------------
class CreateTokenReq(BaseModel):
    user_label: str
    role_pack_codes: list[str] = Field(default_factory=list)
    oa_ref: str | None = None
    expires_in_days: int | None = 90


class TokenInstallChannel(BaseModel):
    """随 token 明文一起返回的安装渠道：前端据此拼「可转发的安装文案」。"""

    channel: str
    label: str
    install_doc_url: str | None = Field(
        None, description="None=未配 gateway_url 或该渠道安装说明尚未构建"
    )


class CreateTokenResp(BaseModel):
    token: str | None
    token_id: int
    user_label: str
    expires_at: UtcDatetime | None
    role_pack_codes: list[str]
    new_token: bool = Field(
        ..., description="True=新建并展示一次；False=已有 token，仅追加了角色绑定"
    )
    install_channels: list[TokenInstallChannel] = Field(
        default_factory=list, description="仅 new_token=True 时填充"
    )


class TokenRolePackInfo(BaseModel):
    code: str
    name: str
    pinned_version: str | None
    current_version: str | None
    effective_version: str | None


class TokenDetailResp(BaseModel):
    id: int
    user_label: str
    status: str
    expires_at: UtcDatetime | None
    oa_ref: str | None
    created_at: datetime
    role_pack_codes: list[str]
    role_packs: list[TokenRolePackInfo] = Field(default_factory=list)


class UpdateTokenExpiresReq(BaseModel):
    """PATCH /tokens/{id}/expires：修改 token 有效期。

    expires_at=None 表示永久不过期；传具体时间则更新为该时刻。
    """

    expires_at: datetime | None = None


class ReplaceTokenRolesReq(BaseModel):
    """PUT /tokens/{id}/roles：全量替换该 token 的角色包绑定列表。

    传入空列表表示清空所有绑定。oa_ref 仅用于新增的绑定记录（diff 后 add 项）。
    """

    role_pack_codes: list[str] = Field(default_factory=list)
    oa_ref: str | None = None


# ---------------- Tables ----------------
class TableMetaUpdateReq(BaseModel):
    description: str | None = None
    sensitivity: str | None = None  # public / internal / sensitive
    columns_json: list[dict[str, Any]] | None = None


# ---------------- Content assets ----------------
# code 在 create 后只读；PATCH 允许任意时刻修改其他字段。
class MetricDefReq(BaseModel):
    code: str
    name: str
    definition: str
    unit: str | None = None
    drilldown_dims: list[str] | None = None
    description: str | None = None


class SqlTemplateReq(BaseModel):
    code: str
    name: str
    sql: str
    params_schema: list[dict[str, Any]] = Field(default_factory=list)
    owner: str | None = None
    description: str | None = None


class MethodDefReq(BaseModel):
    code: str
    name: str
    description: str
    script_example: str | None = None
    script_recommended_deps: str | None = None
    params_schema: list[dict[str, Any]] = Field(default_factory=list)


class MetricDefPatchReq(BaseModel):
    name: str | None = None
    definition: str | None = None
    unit: str | None = None
    drilldown_dims: list[str] | None = None
    description: str | None = None


class SqlTemplatePatchReq(BaseModel):
    name: str | None = None
    sql: str | None = None
    params_schema: list[dict[str, Any]] | None = None
    owner: str | None = None
    description: str | None = None


class MethodDefPatchReq(BaseModel):
    name: str | None = None
    description: str | None = None
    script_example: str | None = None
    script_recommended_deps: str | None = None
    params_schema: list[dict[str, Any]] | None = None


class SystemPromptReq(BaseModel):
    code: str
    name: str
    content: str
    description: str | None = None


class SystemPromptPatchReq(BaseModel):
    name: str | None = None
    content: str | None = None
    description: str | None = None


class WorkflowReq(BaseModel):
    code: str
    name: str
    workflow_md: str
    contract: dict[str, Any] = Field(default_factory=dict)
    description: str | None = None


class WorkflowPatchReq(BaseModel):
    name: str | None = None
    workflow_md: str | None = None
    contract: dict[str, Any] | None = None
    description: str | None = None


# ---------------- Role packs ----------------
class CreateRolePackReq(BaseModel):
    code: str
    name: str
    description: str | None = None


class RolePackMetaPatchReq(BaseModel):
    """PATCH /role-packs/{code} — 修改角色包元数据（name / description）。

    None 表示不动；description 传空串可清空。两个字段都不传则 422。
    description 主要承载路由摘要文案（客户端 ask 前置识别意图所用）。"""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = None


class TableAclEntry(BaseModel):
    """角色包对单张表的访问策略。

    ## allowed_columns 是黑名单，不是白名单（字段名与语义相反，这是历史包袱）

    授权某张表即默认可查它的**全部列**；只有 ``"!列名"`` 形式的条目表示禁查。
    普通列名、``"*"``、空列表都**不构成任何限制**。2026-05 从白名单翻转过来时复用了
    原字段以免 DB 迁移，名字就留下了这个坑——有人按字面理解写了一份"允许列清单"，
    结果是零防护，而且平台当时不报错。

    新代码请用 ``denied_columns`` 这个输入别名（写要禁的列名，不带 ``!``），
    它会被归一化进 ``allowed_columns``，存储形态与 manifest 保持不变。

    注意别名目前是**单向**的：读出来（manifest / 本模型的 dump / MCP 响应）仍是
    ``allowed_columns``，所以"读—改—写"的流程拿不到对称的字段名。彻底的修法是做一次
    迁移把存储列改名，本模型只负责在边界兼容。
    """

    table_name: str
    allowed_columns: list[str] = Field(default_factory=list)
    row_filter_sql: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_columns(cls, data: Any) -> Any:
        """接受语义正确的 ``denied_columns``，并剥离白名单残留。

        **为什么是剥离而不是报错**：正向列名条目不生效（``parse_denied_columns`` 只认
        ``!`` 前缀），所以剥离它们不改变任何行为。而报错会打断一批完全正常的流程——
        后台"基于上一版预填"、data_app ACL 的读—改—写、存量 manifest 重发——那些路径
        原样回传的是没人碰过的历史配置，其中的白名单残留不是当前这个人写错的。
        schema 层区分不了"新写错"与"重放存量"，所以不在这里做教育。

        教育由别处承担：skill 文档与 payload 范例（事故根因，已改）、``denied_columns``
        这个正向别名、审计的 ``table_acl_legacy_allowlist``（warn），以及剥离后
        ``allowed_columns`` 在提案 diff 里肉眼可见地变成 ``[]``。
        """
        if not isinstance(data, dict):
            return data
        denied = data.get("denied_columns")
        if denied is None and "denied_columns" not in data:
            kept, _ = strip_legacy_allowlist(data.get("allowed_columns"))
            return {**data, "allowed_columns": kept} if "allowed_columns" in data else data

        data = dict(data)
        denied = data.pop("denied_columns") or []
        if not isinstance(denied, list):
            raise ValueError('denied_columns 必须是列名数组，如 ["id_card", "phone"]')
        converted = list(dict.fromkeys(to_deny_entry(str(c)) for c in denied))
        # 走到这里 existing 必须是 converted 的子集，否则两个字段在表达不同的意图
        existing, _ = strip_legacy_allowlist(data.get("allowed_columns"))
        if any(c not in converted for c in existing):
            raise ValueError(
                "denied_columns 与 allowed_columns 不能同时给出不同的内容；"
                "推荐只用 denied_columns"
            )
        data["allowed_columns"] = converted
        return data


def _assert_unique_tables(entries: list[TableAclEntry]) -> list[TableAclEntry]:
    """一张表只能配一条 table_acl，重复即拒。

    ``vangogh_table_acl`` 与 ``vangogh_data_app_table_acl`` 的主键都是
    ``(owner_id, table_name)``，重复条目要到 commit 才抛 IntegrityError——admin 侧没有
    对应的 exception handler，用户拿到的是一个裸 500，连哪张表重了都看不出来。

    **为什么是报错而不是静默去重**：两条同名表的禁列与行过滤通常不同，丢掉哪一条都是猜，
    而且失效方向是 fail-open（丢掉更严的那条 = 权限悄悄放宽）。``replace_templates`` 那边
    用 ``dict.fromkeys`` 静默去重是对的——template_code 是无载荷标量，去重零信息损失。

    **为什么抛 VangoghError 而不是 ValueError**：ValueError 会被 pydantic 收进
    ValidationError，再被 ``server.py`` 的 handler 拍平成 code=VALIDATION_ERROR、
    message="请求参数校验失败"，表名只剩在 details 里。VangoghError 则直接穿过校验层到达
    VangoghError handler（请求体解析阶段同样成立），code 与 details.tables 原样保留。
    """
    counts = Counter(e.table_name for e in entries)
    dups = [name for name, n in counts.items() if n > 1]
    if dups:
        raise VangoghError(
            "DUPLICATE_TABLE",
            f"表 ACL 中存在重复的表：{'、'.join(dups)}。"
            "一张表只能配一条 ACL，请把它们合并成一条或删掉多余的",
            422,
            {"tables": dups},
        )
    return entries


TableAclList = Annotated[list[TableAclEntry], AfterValidator(_assert_unique_tables)]
"""table_acl 列表类型：重复表名在边界即不可构造。

挂在类型上而不是让每个 service「记得调」——这样 compose / save_draft / 数据应用 PUT /
提案提交（``change_proposal_svc._validate_payload`` 里的 ``ComposeVersionReq(**payload)``）
全部自动继承，且提案在**提交**那一刻就被拒，而不是拖到 reviewer 点 apply 才炸。
"""


class ComposeVersionReq(BaseModel):
    # 拒绝未知字段：system_prompt / workflow 已升级为独立资产，前端只能传 code；
    # data-collector agent 由全局 system_agents 维护；
    # 三件套 markdown 由 compose_version 自动派生，不接受入参。
    model_config = ConfigDict(extra="forbid")

    version: str
    system_prompt_code: str
    sql_template_codes: list[str] = Field(default_factory=list)
    workflow_codes: list[str] = Field(default_factory=list)
    metric_codes: list[str] = Field(default_factory=list)
    method_codes: list[str] = Field(default_factory=list)
    table_acl: TableAclList = Field(default_factory=list)
    change_summary: str | None = None

    @field_validator("version")
    @classmethod
    def _check_version_format(cls, v: str) -> str:
        if not ROLE_PACK_VERSION_PATTERN.fullmatch(v):
            raise ValueError(
                f"version={v!r} 不符合日期版本号规范 YYYY.MM.DD.N（例 2026.06.05.1）；"
                "禁用 0.1.0 这类语义化版本"
            )
        return v


class ReplaceVersionAssignmentReq(BaseModel):
    """PUT /role-packs/{code}/versions/{version}/assignment：全量替换该版本下的 pin 列表。

    token_ids 必须已 bind 该 role_pack；传入空列表表示清空该版本下所有 pin。
    """

    token_ids: list[int] = Field(default_factory=list)


class BoundRolePackInfo(BaseModel):
    """账号绑定的角色包摘要（角色包 ↔ 运营 1:1 绑定，见 role_pack_operator_svc）。"""

    id: int
    code: str
    name: str


class RolePackOperatorBindReq(BaseModel):
    """绑定/换绑角色运营（PUT 替换语义）。"""

    admin_user_id: int


class DeleteRolePackReq(BaseModel):
    confirmation_code: str


# ---------------- System agents (Chunk 13) ----------------
class SystemAgentCreateReq(BaseModel):
    """新建 draft：(name, version) 必须未存在。"""

    name: str
    version: str
    content_md: str
    change_summary: str | None = None


class SystemAgentPatchReq(BaseModel):
    """只允许改 draft 的 content_md / change_summary。"""

    content_md: str | None = None
    change_summary: str | None = None


class SystemAgentReleaseReq(BaseModel):
    """draft → active；当前 active 自动 archived。

    无需任何请求体字段：updated_by 由已登录 principal 注入。保留空 schema 是为了让
    FastAPI 仍生成一个可序列化的 request model，避免误把 query/header 当 body。
    """


# ---------------- Feedback ----------------
class FeedbackActionReq(BaseModel):
    reason: str | None = None


class CandidateEdits(BaseModel):
    """审批人对单条候选正文的修正；只开放两个自然语言字段（asset_payload 不在页面编辑）。"""

    model_config = ConfigDict(extra="forbid")

    # 长度上限在 feedback_approval_svc._normalize_revision 里按 max(上限, 原文长度) 校验
    summary: str | None = None
    diff_or_new: str | None = None


class CandidateDecisionReq(BaseModel):
    """单条候选的终态决策；candidate_id 仅作回显校验（老数据可空）。

    note / edits 仅在 decision=accept 时有效：审批人对「有价值但不完整 / 不全对」
    的候选补充说明或修正正文，修订版进素材池，原稿保留在反馈与素材的 original 里。
    """

    candidate_id: str | None = None
    decision: Literal["accept", "reject"]
    reason: str | None = None
    note: str | None = Field(default=None, max_length=2000)
    edits: CandidateEdits | None = None


class FeedbackResolveReq(BaseModel):
    """逐条采纳/忽略：decisions 按候选数组顺序，必须全覆盖。"""

    decisions: list[CandidateDecisionReq]
    reason: str | None = None


class FeedbackMaterialProposeReq(BaseModel):
    """从素材池生成提案并标记素材已消费。"""

    target_kind: str
    target_code: str
    kind: str  # new | update
    payload: dict[str, Any]
    rationale: str | None = None
    model_name: str | None = None


# ---------------- Change proposals ----------------
class CreateProposalReq(BaseModel):
    """直建 ChangeProposal（绕过 feedback 链路）。

    主要给运营侧 skill / 工具使用：当外部资料萃取出新资产或要更新现有资产时，
    无需先伪造 feedback。kind=update 时 base_payload 可省略，后端会从现有资产自动填。
    """

    target_kind: str  # metric | method | sql_template | system_prompt | workflow | table_doc | role_pack_version | role_pack_meta | system_agent
    target_code: str
    kind: str  # new | update
    summary: str | None = None
    base_payload: dict[str, Any] | None = None


class AddRevisionReq(BaseModel):
    """新增 revision；source='human' 用于运营手编，source='agent' 用于本地 agent 推送。

    payload 字段集按 target_kind 强校验：
    - metric: {code?, name, definition, unit?, drilldown_dims?}
    - method: {code?, name, description, script_example?, script_recommended_deps?, params_schema?}
    - sql_template: {code?, name, sql, params_schema?, owner?}
    - table_doc: {table_name, description, sensitivity?, columns_json?}
    - system_prompt: {code?, name, content}
    - workflow: {code?, name, workflow_md, contract?}
    - role_pack_version: ComposeVersionReq 字段集
    - system_agent: {name, version, content_md, change_summary?}（apply 仅落 draft，release 仍由运营手动执行）
    code 字段在 kind='new' 时必填；kind='update' 时可省略，沿用 proposal.target_code。
    """

    source: str  # human | agent
    payload: dict[str, Any]
    rationale: str | None = None
    model_name: str | None = None


class SelectRevisionReq(BaseModel):
    revision_id: int


class ApplyProposalReq(BaseModel):
    revision_id: int


# ---------------- Plugin builds ----------------
class PluginChannelInfo(BaseModel):
    channel: str
    channel_dir: str
    current_version: str | None
    built_at: str | None
    sha256: str | None
    latest_filename: str | None
    size_bytes: int | None
    download_url: str | None
    install_doc_filename: str | None = None
    install_doc_url: str | None = None


# ---------------- Admin RBAC ----------------
_ROLE_CODE_PATTERN = r"^[a-z][a-z0-9_]*$"


class AdminUserPatchReq(BaseModel):
    """字段全部可选；role_codes 提供则全量替换（[] 即清空），不提供则不动。"""

    display_name: str | None = Field(default=None, min_length=1, max_length=128)
    is_super: bool | None = None
    status: Literal["active", "disabled"] | None = None
    role_codes: list[str] | None = None


class AdminUserCreateReq(BaseModel):
    """手动建本地账号（用户名 + 初始密码）。密码策略见 common.passwords。"""

    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=1, max_length=128)
    display_name: str | None = Field(default=None, max_length=128)
    is_super: bool = False
    role_codes: list[str] | None = None


class AdminUserResetPasswordReq(BaseModel):
    password: str = Field(min_length=1, max_length=128)


class AdminUserRebindLarkReq(BaseModel):
    """重绑 / 解绑飞书身份。两者都留空即解绑。"""

    lark_open_id: str | None = Field(default=None, max_length=64)
    lark_email: str | None = Field(default=None, max_length=128)


class AdminUserListItem(BaseModel):
    """后台账号列表项。

    「待授权」（飞书首登自动建号 / 手动建号但尚未授权）目前不单独建模，而是前端 UserList.vue
    由 status=active & !is_super & 空 role_codes 就地派生用于发现辅助。若将来需要后端
    筛选 / 导出 / 跨端一致，应把该规则上提为一个 is_pending 计算字段，避免多处分叉。
    """

    id: int
    username: str
    display_name: str
    is_super: bool
    status: str
    role_codes: list[str]
    bound_role_pack: BoundRolePackInfo | None = None
    lark_email: str | None = None
    has_password: bool = False
    last_login_at: datetime | None
    created_at: datetime
    created_by: str | None


class AdminUserDetailResp(BaseModel):
    id: int
    username: str
    display_name: str
    is_super: bool
    status: str
    role_codes: list[str]
    permission_codes: list[str]  # 角色聚合 + is_super 展开后的最终生效权限
    bound_role_pack: BoundRolePackInfo | None = None
    lark_open_id: str | None = None
    lark_email: str | None = None
    has_password: bool = False
    last_login_at: datetime | None
    created_at: datetime
    updated_at: datetime
    created_by: str | None


# ---------------- Admin PAT（后台个人访问令牌）----------------
class CreatePatReq(BaseModel):
    """签发后台个人访问令牌（kind=pat），供运营技能等 headless 客户端 Bearer 调用。

    归属账号由路径 /admin-users/{id}/tokens 指定；expires_in_days=None 表示永久（不建议），默认 90 天。
    """

    label: str | None = Field(default=None, max_length=64)
    expires_in_days: int | None = 90


class CreatePatResp(BaseModel):
    token: str = Field(..., description="明文令牌，仅返回一次，请立即保存")
    id: int
    admin_user_id: int
    username: str
    label: str | None
    expires_at: UtcDatetime | None
    install_channels: list[TokenInstallChannel] = Field(default_factory=list)


class PatListItem(BaseModel):
    id: int
    admin_user_id: int
    username: str
    label: str | None
    status: str
    expires_at: UtcDatetime | None
    last_used_at: datetime | None
    created_at: datetime
    created_by: str | None


class UpdatePatExpiresReq(BaseModel):
    expires_at: datetime | None = None


class AdminRoleCreateReq(BaseModel):
    code: str = Field(min_length=2, max_length=64, pattern=_ROLE_CODE_PATTERN)
    name: str = Field(min_length=1, max_length=128)
    description: str | None = None
    permission_codes: list[str] = Field(default_factory=list)


class AdminRolePatchReq(BaseModel):
    """name/description/permission_codes 全可选；permission_codes 提供则全量替换。"""

    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = None
    permission_codes: list[str] | None = None


class AdminRoleListItem(BaseModel):
    id: int
    code: str
    name: str
    description: str | None
    # 内置角色（如「角色运营」）由系统维护，前端据此禁用编辑/删除入口。
    builtin: bool = False
    user_count: int
    permission_count: int


class AdminRoleDetailResp(BaseModel):
    id: int
    code: str
    name: str
    description: str | None
    builtin: bool = False
    permission_codes: list[str]
    user_count: int
    created_at: datetime
    updated_at: datetime
    created_by: str | None


class AdminSessionResp(BaseModel):
    username: str
    display_name: str
    is_super: bool
    # 一律经飞书会话令牌或 PAT 登录（均落 db 账号）
    source: Literal["token"]
    user_id: int | None
    permissions: list[str]
    # 角色运营绑定：非超管有绑定时非空，前端据此展示「仅本角色」提示条；超管恒为 None。
    bound_role_pack: BoundRolePackInfo | None = None


# ---------------- Data apps（对外 SQL 取数服务）----------------
class CreateDataAppReq(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    description: str | None = None
    allow_free_sql: bool = False
    rate_per_second: int | None = Field(default=None, ge=1)
    rate_per_minute: int | None = Field(default=None, ge=1)


class DataAppPatchReq(BaseModel):
    """PATCH /data-apps/{id}；None 表示不动该字段。"""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = None
    status: Literal["active", "disabled", "archived"] | None = None
    allow_free_sql: bool | None = None
    rate_per_second: int | None = Field(default=None, ge=1)
    rate_per_minute: int | None = Field(default=None, ge=1)
    # 区分「不动限流」与「清空限流回退全局默认」：True 时把两个限流字段置 NULL
    clear_rate_limit: bool = False


class ReplaceDataAppAclReq(BaseModel):
    entries: TableAclList = Field(default_factory=list)


class ReplaceDataAppTemplatesReq(BaseModel):
    template_codes: list[str] = Field(default_factory=list)


class CreateDataAppKeyReq(BaseModel):
    name: str | None = Field(default=None, max_length=64)
    expires_in_days: int | None = Field(default=None, ge=1)


class CreateDataAppKeyResp(BaseModel):
    api_key: str  # 一次性明文，仅创建响应返回
    key_id: int
    key_prefix: str
    expires_at: UtcDatetime | None


class DataAppDryRunReq(BaseModel):
    mode: Literal["sql", "template"]
    sql: str | None = None
    template_code: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
