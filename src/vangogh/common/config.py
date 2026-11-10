"""统一配置加载。PRD §5.3.2 + §15.1。

配置格式：INI（configparser）。通过环境变量 ``VANGOGH_CONFIG`` 指向 ``config.ini``。
模板见 ``deploy/config/config.ini.example`` 与 ``deploy/config/config.dev.ini``。
"""
from __future__ import annotations

import configparser
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, Field, field_validator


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


class BusinessDuckdbCfg(BaseModel):
    """业务侧只读数据源：本地 DuckDB 单文件库。

    部署机直接挂载 `.duckdb` 文件；gateway 进程以只读方式打开，无需账号密码。
    ``database`` 必须由 ``config.ini`` 配置，留空意味着启动时业务查询会立刻报
    ``BUSINESS_DB_UNAVAILABLE``——这是显式约束，避免把开发机绝对路径写死到源码。
    保留 ``allowed_schemas`` 做反射范围裁剪（DuckDB 默认 schema 为 ``main``）。
    """

    database: str = ""
    allowed_schemas: CsvList = Field(default_factory=lambda: ["main"])
    query_timeout_ms: int = 30000
    row_limit: int = 10000
    default_limit: int = 1000
    # 单个 DuckDB 实例的内存上限（如 "8GB"）/ 查询线程数；留空沿用 DuckDB 默认。说明见 config.ini.example
    memory_limit: str = ""
    threads: int | None = None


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
    per_second: int = 5
    per_minute: int = 50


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
    """新反馈飞书卡片推送（复用 [lark] 的 app_id/app_secret 凭据）。

    enabled=False（默认）时 gateway 不推送、admin 不起长连接消费线程。
    enabled=True 但 [lark] 凭据缺失时同样按未启用处理（warn 一次，不 crash）——
    推送是旁路能力，不应影响主链路启动。
    fallback_open_ids：角色包未绑定运营（或绑定账号已禁用 / 无 open_id）时的兜底接收人。
    admin_base_url 用于卡片「后台查看详情」链接前缀（不带尾斜杠），如 https://vangogh-admin.example.com。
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
        raise FileNotFoundError(f"data_source api_key_file not found: {path}")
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
    """

    log_all_tools: bool = True
    log_external_meta: bool = False


class AppConfig(BaseModel):
    server: ServerCfg = Field(default_factory=ServerCfg)
    business_duckdb: BusinessDuckdbCfg = Field(default_factory=BusinessDuckdbCfg)
    platform_mysql: PlatformMysqlCfg = Field(default_factory=PlatformMysqlCfg)
    rate_limit: RateLimitCfg = Field(default_factory=RateLimitCfg)
    logging: LoggingCfg = Field(default_factory=LoggingCfg)
    admin: AdminCfg = Field(default_factory=AdminCfg)
    auth: AuthCfg = Field(default_factory=AuthCfg)
    lark: LarkCfg = Field(default_factory=LarkCfg)
    lark_notify: LarkNotifyCfg = Field(default_factory=LarkNotifyCfg)
    external_api: ExternalApiCfg = Field(default_factory=ExternalApiCfg)
    audit: AuditCfg = Field(default_factory=AuditCfg)
    template_render: TemplateRenderCfg = Field(default_factory=TemplateRenderCfg)
    # {code: cfg}，由 get_config() 从 [data_source.<code>] 段收集（INI 无嵌套段，
    # 用段名带点表达多实例）。pydantic 默认丢弃未知 section，必须显式聚合。
    data_sources: dict[str, DataSourceCfg] = Field(default_factory=dict)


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
    _collect_data_source_sections(raw)
    return AppConfig.model_validate(raw)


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
