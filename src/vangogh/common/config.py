"""统一配置加载。

配置格式：INI（configparser）。通过环境变量 ``VANGOGH_CONFIG`` 指向 ``config.ini``。
模板见 ``deploy/config/config.ini.example`` 与 ``deploy/config/config.dev.ini``。
"""
from __future__ import annotations

import configparser
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, Field, field_validator
from sqlglot.dialects.dialect import Dialect


def _csv_to_list(v: Any) -> Any:
    """INI 里逗号分隔的字符串 → list[str]（去空白、丢空项）；非字符串原样返回。"""
    if isinstance(v, str):
        return [s.strip() for s in v.split(",") if s.strip()]
    return v


# 逗号分隔字符串自动解析为列表的字段类型，供多处配置复用。
CsvList = Annotated[list[str], BeforeValidator(_csv_to_list)]


class ServerCfg(BaseModel):
    host: str = "0.0.0.0"
    port: int = 8089
    static_dir: str = "static"
    gateway_url: str | None = None
    # MCP 路由（/mcp/v1）允许的浏览器来源，逗号分隔，如 https://a.example.com。
    # 没带 Origin 的请求（命令行客户端）不受影响；带了但不在名单内的回 403。
    allowed_origins: CsvList = Field(default_factory=list)


class BusinessDbCfg(BaseModel):
    """本地业务库用哪种引擎。对应的连接参数写在 ``[business_duckdb]`` / ``[business_mysql]``。"""

    engine: Literal["duckdb", "mysql"] = "duckdb"


class BusinessLimitsCfg(BaseModel):
    """两种引擎共用的超时与结果上限；写在所选引擎自己的配置段里。"""

    query_timeout_ms: int = 30000
    row_limit: int = 10000
    default_limit: int = 1000
    # MCP 模型通道（JSON-RPC）专用的结果上限。脚本通道（REST /mcp/v1/<tool>）、对外取数
    # 接口与后台试跑仍用上面两项——那边的调用方是程序，结果不进模型上下文。
    # 没写 LIMIT 时注入的默认行数；需要更多时模型显式写 LIMIT（仍受 row_limit 封顶）。
    mcp_default_limit: int = 5000
    # 一次结果序列化后的总大小上限（字节），超出按整行截断并在响应里标明
    mcp_max_result_bytes: int = 1048576
    # 单个单元格的最大字符数，超出截断（长文本列一格就能占满上下文）
    mcp_max_cell_chars: int = 2000


class BusinessDuckdbCfg(BusinessLimitsCfg):
    """业务侧只读数据源：本地 DuckDB 单文件库。

    部署机直接挂载 ``.duckdb`` 文件；gateway 进程以只读方式打开，无需账号密码。
    ``database`` 留空意味着业务查询会立刻报 ``BUSINESS_DB_UNAVAILABLE``：显式约束，
    不把任何环境的路径写死到源码。``allowed_schemas`` 用于裁剪反射范围。
    """

    database: str = ""
    allowed_schemas: CsvList = Field(default_factory=lambda: ["main"])
    # 单个 DuckDB 实例的内存上限（如 "8GB"）/ 查询线程数；留空沿用 DuckDB 默认。说明见 config.ini.example
    memory_limit: str = ""
    threads: int | None = None


class BusinessMysqlCfg(BusinessLimitsCfg):
    """业务侧只读数据源：MySQL 8.0 及协议兼容的数据库。

    网关只应配置**只读账号**——账号权限是第一道写保护，连接级
    ``transaction_read_only=1`` 是第二道，sql_guard 黑名单是第三道。
    ``host`` 留空意味着业务查询会立刻报 ``BUSINESS_DB_UNAVAILABLE``。
    ``query_timeout_ms`` 会设为会话级 ``max_execution_time``，同时是网关等待上限的基准。

    口令与 ``[data_source.*]`` 同范式（password / password_file 二选一），
    ``password_file`` 已配置而文件不存在时**直接报错**，不静默回落 ``password``。
    """

    host: str = ""
    port: int = 3306
    database: str = ""
    user: str = ""
    password: str = ""
    password_file: str | None = None
    pool_max: int = 10
    connect_timeout_sec: float = 10.0

    def resolve_password(self) -> str:
        if self.password_file:
            return _read_key_file(self.password_file)
        return self.password


class TemplateRenderCfg(BaseModel):
    """sql_template 渲染层的资源上限与应急开关。

    ``jinja_enabled`` 是降级闸门：置 false 后含 Jinja2 语法的模板直接返回
    ``TEMPLATE_ENGINE_DISABLED``，纯 ``:name`` 模板不受影响。这样运维遇到渲染层
    事故可以"改 config.ini + 重启"秒级止血，不必回滚代码。
    """

    jinja_enabled: bool = True
    # 数组参数展开上限：防止一个 IN (...) 展开出十万个字面量把 SQL 撑爆
    max_array_items: int = 200
    # 渲染结果字符数上限：控制模板 × 参数的组合爆炸
    max_rendered_chars: int = 200000
    # 传了 params_schema 未声明的 key 时是否报错。默认 true——静默丢弃会让 typo
    # 表现为"参数没生效"，排查成本极高
    strict_unknown_params: bool = True


class PlatformMysqlCfg(BaseModel):
    host: str = "127.0.0.1"
    port: int = 3306
    schema_name: str = Field(default="vangogh", alias="schema")
    user: str = "vangogh_app"
    password: str = ""
    password_file: str | None = None

    model_config = {"populate_by_name": True}

    def resolve_password(self) -> str:
        if self.password_file and Path(self.password_file).exists():
            return Path(self.password_file).read_text().strip()
        return self.password

    def dsn(self) -> str:
        pwd = self.resolve_password()
        return (
            f"mysql+aiomysql://{self.user}:{pwd}@{self.host}:{self.port}/{self.schema_name}"
            "?charset=utf8mb4"
        )


class RateLimitCfg(BaseModel):
    """MCP 通道按 token 限流。只数工具调用：握手、取清单、心跳、通知不计。

    取数类工具（真正压后端库的）走令牌桶：平均每秒 per_second 次，允许一次突发 burst 次，
    另有每分钟 per_minute 的总上限。其余工具（角色清单、可达性探测、同步类）只受
    meta_per_minute 的宽松上限约束，客户端启动时的并发探测不会把自己限住。
    """

    per_second: int = 5
    burst: int = 10
    per_minute: int = 60
    meta_per_minute: int = 300


class LoggingCfg(BaseModel):
    level: str = "INFO"


class AdminCfg(BaseModel):
    port: int = 8090
    # 对外子路径前缀（如 /vangogh）：反代不剥前缀透传时由后端中间件剥掉；空 = 关闭
    public_prefix: str = ""


class AuthCfg(BaseModel):
    """后台登录方式。providers 为启用的登录通道（逗号分隔），可选值：

    - local：本地账号（用户名 + 密码，scrypt 哈希）。首个超管用 `vangogh-admin create-superuser` 建。
    - lark ：飞书 OAuth 扫码登录（还需 [lark] enabled=true 且填好 app_id / app_secret / redirect_uri）。

    两种通道签发同一种会话令牌（admin_tokens.kind='session'），后续鉴权与 RBAC 完全一致。
    session_ttl_days 控制本地登录签发的会话令牌有效期（飞书登录沿用 [lark] session_ttl_days）。
    """

    providers: CsvList = Field(default_factory=lambda: ["local"])
    session_ttl_days: int = 7

    @field_validator("providers")
    @classmethod
    def _check_providers(cls, v: list[str]) -> list[str]:
        allowed = {"local", "lark"}
        bad = [p for p in v if p not in allowed]
        if bad:
            raise ValueError(f"unknown auth providers: {bad}; allowed: {sorted(allowed)}")
        return v


class LarkCfg(BaseModel):
    """飞书（Lark）应用配置：可选的 OAuth 登录通道 + 反馈卡片推送共用的应用凭据。

    enabled=False（默认）时不挂载 /auth/lark/* 路由。作为登录通道还需 [auth] providers 含 lark。
    host 为飞书开放平台域名：国内版 https://open.feishu.cn（默认），国际版 https://open.larksuite.com。
    redirect_uri 必须与飞书开放平台「安全设置 · 重定向 URL」完全一致，
    指向后端回调 `<admin_base>/admin/api/v1/auth/lark/callback`。
    session_ttl_days 控制飞书登录后端签发的会话令牌有效期。
    super_open_ids 指定「超级管理员」：飞书登录后 open_id 命中即拥有全部权限
    （配置为准，不落库，加/删下次登录即生效）。
    """

    enabled: bool = False
    app_id: str = ""
    app_secret: str = ""
    redirect_uri: str = ""
    session_ttl_days: int = 15
    super_open_ids: CsvList = Field(default_factory=list)
    host: str = "https://open.feishu.cn"

    @field_validator("host")
    @classmethod
    def _strip_host(cls, v: str) -> str:
        return v.rstrip("/")


class LarkNotifyCfg(BaseModel):
    """新反馈飞书通知卡片推送（复用 [lark] 的 app_id/app_secret 凭据）。

    卡片只做通知 + 跳转后台处理入口，不承载审批交互。
    enabled=False（默认）时 gateway 不推送、admin 不做卡片状态同步。
    enabled=True 但 [lark] 凭据缺失时同样按未启用处理（warn 一次，不 crash）——
    推送是旁路能力，不应影响主链路启动。
    fallback_open_ids：角色包未绑定运营（或绑定账号已禁用 / 无 open_id）时的兜底接收人。
    admin_base_url 用于卡片「去后台处理 / 后台查看详情」链接前缀（不带尾斜杠），如 https://vangogh-admin.example.com。
    """

    enabled: bool = False
    fallback_open_ids: CsvList = Field(default_factory=list)
    admin_base_url: str = ""
    send_timeout_sec: float = 5.0


class ExternalApiCfg(BaseModel):
    """对外 SQL 取数服务（/api/v1，数据应用通道）。

    enabled=False（默认）时 gateway 不挂载 /api/v1 路由。
    默认限流为应用级（同一应用多 key 共享），应用可在后台单独覆盖。
    """

    enabled: bool = False
    default_per_second: int = 5
    default_per_minute: int = 100


_DATA_SOURCE_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")

# INI section 前缀：一个远程数据源一段，如 [data_source.example]。
_DATA_SOURCE_SECTION_PREFIX = "data_source."


REMOTE_DEFAULT_DIALECT = "duckdb"
"""远程数据源未配置 ``dialect`` 时的缺省 sqlglot 方言。"""


class DataSourceCfg(BaseModel):
    """远程 SQL-over-HTTP 数据源。

    config.ini 是数据源的**唯一真源**（刻意不建 DB 表，避免凭证在 config、
    元信息在 DB 的双真源漂移）；``tables_meta.source_code`` 只是对段 code 的
    弱引用。enabled=False 或段被删除时，引用该源的表查询 fail-closed 返回
    ``DATA_SOURCE_UNAVAILABLE``，绝不静默回落本地库。

    凭证与 platform_mysql 同范式（api_key / api_key_file 二选一），但修正其
    已知坑：``api_key_file`` 已配置而文件不存在时**直接报错**，不静默回落
    ``api_key``——静默回落会把"文件路径写错"伪装成"key 无效"，排查成本极高。
    """

    enabled: bool = False
    # 含 API 前缀、不带尾斜杠，如 https://data-api.example.com/data-api/v1
    base_url: str = ""
    api_key: str = ""
    api_key_file: str | None = None
    # 网关侧整体超时：略大于远端服务器超时（如 30s），让语义更准的远端
    # QUERY_TIMEOUT 先到达，而不是本地先掐断只剩一个笼统的网络错误。
    timeout_sec: float = 40.0
    # 响应体大小上限（content-length 头 + 流式累计双重检查）
    max_response_mb: int = 64
    # admin 进程按此周期把已登记表的结构从远端重同步进 tables_meta（分钟，0=关闭）。
    # 远端动态列（如远端新增类别 c_N）与列口径变更靠它落地，不再依赖人工点同步。
    auto_sync_interval_min: int = Field(default=60, ge=0)
    # 远端接受的 SQL 方言（sqlglot 方言名）。sql_guard 必须用与执行端**同一种**方言
    # 解析与生成 SQL，否则字符串/注释的词法分歧可以绕过表 ACL。
    dialect: str = REMOTE_DEFAULT_DIALECT

    @field_validator("dialect")
    @classmethod
    def _known_dialect(cls, v: str) -> str:
        try:
            Dialect.get_or_raise(v)
        except ValueError as e:
            raise ValueError(f"未知的 sqlglot 方言: {v!r}") from e
        return v

    def resolve_api_key(self) -> str:
        if self.api_key_file:
            return _read_key_file(self.api_key_file)
        return self.api_key


@lru_cache(maxsize=32)
def _read_key_file(path: str) -> str:
    """读密钥文件（进程内缓存，换 key 文件内容需重启——与改 config.ini 同口径）。

    文件不存在时抛错（异常不入缓存，每次调用都会重查），保持 fail-fast 语义。
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"secret file not found: {path}")
    return p.read_text().strip()


class AuditCfg(BaseModel):
    """调用审计写入策略。

    log_all_tools=True（默认）时，网关对**每个** MCP 工具调用都落一条 audit_log
    （run_query / run_template_sql / submit_feedback 自带审计，不重复写），这是
    运营分析「访问活跃用户」口径成立的前提——会话启动打的 list_role_packs /
    get_role_pack / get_system_agent 否则一条记录都没有。
    若写入量超出预期，置 False 即退回「只有取数与反馈落库」的旧行为。

    log_external_meta 是对外链路（/api/v1）上的同一件事：/me、/tables、
    /templates 这些元数据接口此前一条审计都不写，于是「数据应用」视角下的工具
    构成只有 api.query 与 api.run_template 两根柱子，与客户端侧的全工具口径不
    对等。默认 False：打开会让对外调用量出现一次台阶，需要在灰度时点上说明，
    因此交由部署方显式开启而不是随代码上线。

    log_sql 控制取数类调用是否把**实际执行的 SQL 原文**（截断到 4KB）写进 details.sql，
    供审计中心下钻「具体查了什么」。默认 False：过滤条件里可能带手机号等敏感值，只存
    sha256 摘要；需要排查明细的团队自行打开，查看权限与审计中心一致（audit.read）。
    """

    log_sql: bool = False
    log_all_tools: bool = True
    log_external_meta: bool = False


class ClientUpdateCfg(BaseModel):
    """客户端版本落后时，网关在 MCP 工具返回里附带的「有新版本」提示。

    网关拿请求头 ``X-Vangogh-Client`` 里的插件版本和 ``static/download`` 下已发布的版本比，
    落后就在工具结果前面加一段给模型看的提示（先停下让用户选：现在更新 / 先继续）。
    提示打扰到用户或文案要改时，把 notice_enabled 置 false 即可停掉，不用发版。
    notice_channels 是逗号分隔的渠道名（与发布渠道同名），只对列出的渠道提示。
    """

    notice_enabled: bool = True
    notice_channels: str = "claude-code,codex"

    def channels(self) -> frozenset[str]:
        return frozenset(c.strip() for c in self.notice_channels.split(",") if c.strip())


class AppConfig(BaseModel):
    server: ServerCfg = Field(default_factory=ServerCfg)
    business_db: BusinessDbCfg = Field(default_factory=BusinessDbCfg)
    business_duckdb: BusinessDuckdbCfg = Field(default_factory=BusinessDuckdbCfg)
    business_mysql: BusinessMysqlCfg = Field(default_factory=BusinessMysqlCfg)
    platform_mysql: PlatformMysqlCfg = Field(default_factory=PlatformMysqlCfg)
    rate_limit: RateLimitCfg = Field(default_factory=RateLimitCfg)
    logging: LoggingCfg = Field(default_factory=LoggingCfg)
    admin: AdminCfg = Field(default_factory=AdminCfg)
    auth: AuthCfg = Field(default_factory=AuthCfg)
    lark: LarkCfg = Field(default_factory=LarkCfg)
    lark_notify: LarkNotifyCfg = Field(default_factory=LarkNotifyCfg)
    external_api: ExternalApiCfg = Field(default_factory=ExternalApiCfg)
    audit: AuditCfg = Field(default_factory=AuditCfg)
    client_update: ClientUpdateCfg = Field(default_factory=ClientUpdateCfg)
    template_render: TemplateRenderCfg = Field(default_factory=TemplateRenderCfg)
    # {code: cfg}，由 get_config() 从 [data_source.<code>] 段收集（INI 无嵌套段，
    # 用段名带点表达多实例）。pydantic 默认丢弃未知 section，必须显式聚合。
    data_sources: dict[str, DataSourceCfg] = Field(default_factory=dict)

    @property
    def business_limits(self) -> BusinessLimitsCfg:
        """当前业务库引擎的超时与结果上限。"""
        return self.business_mysql if self.business_db.engine == "mysql" else self.business_duckdb


def _load_ini(path: str | Path) -> dict[str, Any]:
    parser = configparser.ConfigParser()
    # 保留键名大小写（默认 ConfigParser 会把 key 转小写，正好契合现有字段名，但显式声明意图）
    parser.optionxform = str  # type: ignore[assignment]
    read = parser.read(path, encoding="utf-8")
    if not read:
        raise FileNotFoundError(f"VANGOGH_CONFIG points to missing file: {path}")
    return {section: dict(parser.items(section)) for section in parser.sections()}


_DEFAULT_CONFIG_PATH = Path("deploy/config/config.ini")


@lru_cache(maxsize=1)
def get_config() -> AppConfig:
    # 优先用 VANGOGH_CONFIG；否则回退到 CWD 下的 ./deploy/config/config.ini（systemd WorkingDirectory 命中此约定）；
    # 都没有就走纯默认值（仅适用于本地测试场景）。
    raw: dict[str, Any] = {}
    path = os.environ.get("VANGOGH_CONFIG")
    if path:
        raw = _load_ini(path)
    elif _DEFAULT_CONFIG_PATH.exists():
        raw = _load_ini(_DEFAULT_CONFIG_PATH)
    _check_business_engine(raw)
    _collect_data_source_sections(raw)
    return AppConfig.model_validate(raw)


def _check_business_engine(raw: dict[str, Any]) -> None:
    """配了 ``[business_mysql]`` 却没选引擎、又没有 DuckDB 段时启动即报错。

    engine 缺省是 duckdb，不拦的话进程照常起来、MySQL 配置被静默忽略、所有本地查询都 503。
    """
    engine = (raw.get("business_db") or {}).get("engine")
    if not engine and "business_mysql" in raw and "business_duckdb" not in raw:
        raise ValueError(
            "config.ini 配了 [business_mysql] 但没有选用它："
            "请加上 [business_db] 段并写 engine = mysql"
        )


def _collect_data_source_sections(raw: dict[str, Any]) -> None:
    """把 ``[data_source.<code>]`` 段就地聚合成 ``raw["data_sources"] = {code: 段}``。

    pydantic 对未知 section 是静默丢弃（extra=ignore），不做这步预处理的话
    数据源段会悄悄失效且不报错（原段名留在 raw 里无妨，同样会被忽略）。
    code 非法时 fail-fast——它要写进 ``tables_meta.source_code``（String(32)），
    也要出现在错误信息与审计里。
    """
    sources: dict[str, Any] = {}
    for section, values in raw.items():
        if not section.startswith(_DATA_SOURCE_SECTION_PREFIX):
            continue
        code = section[len(_DATA_SOURCE_SECTION_PREFIX):]
        if not _DATA_SOURCE_CODE_RE.match(code):
            raise ValueError(
                f"invalid data_source code in config section [{section}]: "
                f"expected {_DATA_SOURCE_CODE_RE.pattern}"
            )
        sources[code] = values
    if sources:
        raw["data_sources"] = sources


def reset_config_cache() -> None:
    get_config.cache_clear()


def enabled_auth_providers(cfg: AppConfig | None = None) -> list[str]:
    """实际可用的后台登录通道（保序）。lark 需同时在 [auth] providers 中且 [lark] enabled。"""
    cfg = cfg or get_config()
    out: list[str] = []
    for p in cfg.auth.providers:
        if p == "lark" and not cfg.lark.enabled:
            continue
        if p not in out:
            out.append(p)
    return out


def lark_host() -> str:
    """飞书开放平台域名（[lark] host），OAuth 登录 / 卡片推送 / 长连接共用。"""
    return get_config().lark.host
