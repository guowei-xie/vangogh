"""PRD §9.2 错误码统一定义。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass
class VangoghError(Exception):
    code: str
    message: str
    http_status: int = 400
    details: dict[str, Any] | None = None
    # 可观测性字段（由中间件/handler 填充；见 gateway/middleware.py）
    # - stage: 错误发生的执行阶段，如 "db.connect" / "db.query" / "sql.parse" / "acl.check"
    # - data_source_key: 底层数据源标识，如 "mysql.strategy_superset.primary"
    # - trace_id: 请求级追踪 ID，统一由中间件注入到响应 details
    stage: str | None = None
    data_source_key: str | None = None
    trace_id: str | None = field(default=None, repr=False)
    # 限流场景下用：retry_after 秒数；中间件据此设置 Retry-After 响应头
    retry_after: int | None = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        details: dict[str, Any] = dict(self.details) if self.details else {}
        if self.stage:
            details.setdefault("stage", self.stage)
        if self.data_source_key:
            details.setdefault("data_source_key", self.data_source_key)
        if self.trace_id:
            details.setdefault("trace_id", self.trace_id)
        if details:
            out["details"] = details
        return out


class TokenInvalid(VangoghError):
    def __init__(self, msg: str = "token 不存在或已失效") -> None:
        super().__init__("TOKEN_INVALID", msg, 401)


class RoleNotGranted(VangoghError):
    def __init__(self, role_code: str) -> None:
        super().__init__(
            "ROLE_NOT_GRANTED",
            f"role_code={role_code} 未授权给当前 token",
            403,
            {"role_code": role_code},
        )


class ForbiddenTable(VangoghError):
    def __init__(self, table: str, role_code: str) -> None:
        super().__init__(
            "FORBIDDEN_TABLE",
            f"表 {table} 不在 {role_code} 可见范围",
            403,
            {"table": table, "role_code": role_code},
        )


class ForbiddenColumn(VangoghError):
    def __init__(self, table: str, column: str) -> None:
        super().__init__(
            "FORBIDDEN_COLUMN",
            f"列 {table}.{column} 不允许",
            403,
            {"table": table, "column": column},
        )


class SqlParseFailed(VangoghError):
    def __init__(self, detail: str) -> None:
        super().__init__("SQL_PARSE_FAILED", f"SQL 解析失败: {detail}", 400)


class ForbiddenStmt(VangoghError):
    def __init__(self, detail: str) -> None:
        super().__init__("FORBIDDEN_STMT", detail, 403)


class ForbiddenFunc(VangoghError):
    def __init__(self, func: str) -> None:
        super().__init__("FORBIDDEN_FUNC", f"禁用函数: {func}", 403, {"func": func})


class RateLimited(VangoghError):
    def __init__(
        self,
        *,
        retry_after: int = 1,
        window_sec: int | None = None,
        limit: int | None = None,
    ) -> None:
        details: dict[str, Any] = {}
        if window_sec is not None:
            details["window_sec"] = window_sec
        if limit is not None:
            details["limit"] = limit
        super().__init__(
            "RATE_LIMITED",
            "请求频率过高",
            429,
            details or None,
        )
        self.retry_after = retry_after


class ApiKeyInvalid(VangoghError):
    """对外取数服务：API key 不存在、已吊销或已过期。"""

    def __init__(self, msg: str = "API key 不存在或已失效") -> None:
        super().__init__("API_KEY_INVALID", msg, 401)


class DataAppDisabled(VangoghError):
    """对外取数服务：key 有效但所属数据应用已停用/归档。"""

    def __init__(self, app_code: str) -> None:
        super().__init__(
            "DATA_APP_DISABLED",
            f"数据应用 {app_code} 已停用",
            403,
            {"app_code": app_code},
        )


class FreeSqlDisabled(VangoghError):
    """对外取数服务：应用未开启自由 SQL 能力。"""

    def __init__(self, app_code: str) -> None:
        super().__init__(
            "FREE_SQL_DISABLED",
            f"数据应用 {app_code} 未开启自由 SQL，请改用模板取数接口",
            403,
            {"app_code": app_code, "hint": "POST /api/v1/templates/{code}/run"},
        )


class QueryTimeout(VangoghError):
    def __init__(self) -> None:
        super().__init__(
            "QUERY_TIMEOUT",
            "业务库查询超时",
            504,
            {
                "hint": "大表/全表扫描；检查 SQL 选择性或调高 business_duckdb.query_timeout_ms",
            },
        )


class TemplateNotFound(VangoghError):
    def __init__(self, tpl: str) -> None:
        super().__init__("TEMPLATE_NOT_FOUND", f"模板 {tpl} 不存在或未授权", 404)


class TemplateSchemaRequired(VangoghError):
    """Jinja 模板必须声明 params_schema——不知道哪些参数落标识符位置就无法安全渲染。"""

    def __init__(self, tpl: str) -> None:
        super().__init__(
            "TEMPLATE_SCHEMA_REQUIRED",
            f"模板 {tpl} 使用了 Jinja2 语法但未声明 params_schema，无法安全渲染",
            422,
            {
                "template_code": tpl,
                "hint": "在 sql_template.params_schema 中声明每个参数的 name/type；"
                "标识符位置（直接当列名用）的参数须标 identifier: true",
            },
        )


class TemplateEngineDisabled(VangoghError):
    """应急降级开关：template_render.jinja_enabled=false 时拒绝渲染 Jinja 模板。"""

    def __init__(self, tpl: str) -> None:
        super().__init__(
            "TEMPLATE_ENGINE_DISABLED",
            f"模板 {tpl} 需要 Jinja2 渲染引擎，但该引擎已被配置禁用",
            503,
            {
                "template_code": tpl,
                "hint": "运维在 config.ini 的 [template_render] 段把 jinja_enabled 置回 true "
                "并重启 gateway/admin",
            },
        )


class TemplateParamInvalid(VangoghError):
    """参数值不合法：类型不符、未声明、缺必填、超上限、标识符不在白名单。"""

    def __init__(
        self,
        param: str,
        reason: str,
        *,
        allowed: list[str] | None = None,
        template_code: str | None = None,
    ) -> None:
        details: dict[str, Any] = {"param": param, "reason": reason}
        if template_code:
            details["template_code"] = template_code
        if allowed is not None:
            # 白名单可能上百项，只回前 N 个够人判断，避免把整张表结构抖进错误信息
            details["allowed_sample"] = sorted(allowed)[:20]
            details["allowed_count"] = len(allowed)
        super().__init__("TEMPLATE_PARAM_INVALID", f"参数 {param} 不合法：{reason}", 422, details)


class TemplateIdentifierWhitelistUnavailable(VangoghError):
    """标识符白名单为空——表元数据未登记，或全部列都被 ACL 禁掉了。"""

    def __init__(self, param: str, *, template_code: str | None = None) -> None:
        details: dict[str, Any] = {"param": param}
        if template_code:
            details["template_code"] = template_code
        details["hint"] = (
            "该参数落标识符位置，但可用列白名单为空。检查：① 后台「表元数据」是否已同步"
            "本角色可见表的列信息（columns_json 非空）；② 或给该参数在 params_schema 里"
            "补 enum 显式声明可选列"
        )
        super().__init__(
            "TEMPLATE_IDENTIFIER_WHITELIST_UNAVAILABLE",
            f"参数 {param} 的标识符白名单不可用",
            503,
            details,
        )


class TemplateUnsafe(VangoghError):
    """模板正文本身不安全/不可渲染——在提案入库期与渲染期都会拒。

    这是**模板作者**的问题（半可信输入），不是调用方传参的问题；
    区别于 TemplateParamInvalid（后者是调用方 params 的问题）。
    """

    def __init__(self, tpl: str, rule: str, reason: str, *, snippet: str | None = None) -> None:
        details: dict[str, Any] = {"template_code": tpl, "rule": rule, "reason": reason}
        if snippet:
            details["snippet"] = snippet[:200]
        super().__init__(
            "TEMPLATE_UNSAFE", f"模板 {tpl} 违反渲染安全规则 {rule}：{reason}", 422, details
        )


class TemplateRenderFailed(VangoghError):
    """渲染期 Jinja 抛错（语法错 / 未定义变量 / 沙箱拦截）的统一包装。

    不包装成 500——这些都是模板正文或入参的问题，属调用方可修的 4xx。
    """

    def __init__(self, tpl: str, reason: str, *, kind: str = "render") -> None:
        super().__init__(
            "TEMPLATE_RENDER_FAILED",
            f"模板 {tpl} 渲染失败：{reason}",
            400,
            {"template_code": tpl, "kind": kind, "reason": reason},
        )


class TableNotFound(VangoghError):
    def __init__(self, table: str, where: str = "元数据") -> None:
        super().__init__("TABLE_NOT_FOUND", f"表 {table} {where}不存在", 404)


class TableArchived(VangoghError):
    def __init__(self, tables: list[str]) -> None:
        super().__init__(
            "TABLE_ARCHIVED",
            f"表 {'、'.join(tables)} 已下线，不可再查询；请改用替代表或联系运营",
            404,
            details={"tables": tables},
        )


class BusinessDbUnavailable(VangoghError):
    def __init__(self, detail: str) -> None:
        super().__init__(
            "BUSINESS_DB_UNAVAILABLE",
            detail,
            503,
            {
                "hint": "业务库不可达（连接被拒/IO 失败）；确认 .duckdb 文件挂载与权限，"
                "或重启 gateway 后重试",
                "fix_command": "/vangogh:doctor",
            },
        )


# hint / fix_command 写进 details 是给"调用方一眼能用"的处置建议：
# - hint 是中文一句话，模型可以直接转给用户、doctor 可以直接打印
# - fix_command 是可执行 slash command，doctor / IDE 可以做成一键按钮
# 三个 backend_* 错误都共享相似的诊断动线：先 /vangogh:doctor 看哪些表挂了，
# 再 /vangogh:collect 报 infra_bug 让运营人跟进数据源同步。


class BackendTableMissing(VangoghError):
    """ACL 校验通过但底层数据源中表不存在；区别于 TABLE_NOT_FOUND（元数据未登记）。"""

    def __init__(self, table: str) -> None:
        super().__init__(
            "BACKEND_TABLE_MISSING",
            f"表 {table} 在底层数据源中不存在（元数据已登记，疑似数据源迁移或表名变更）",
            404,
            {
                "table": table,
                "hint": "元数据已登记但底层不存在 → 数据源迁移/表名变更/未挂载；"
                "先跑 /vangogh:doctor 看是哪一类，再 /vangogh:collect 上报 infra_bug",
                "fix_command": "/vangogh:doctor",
            },
        )


class BackendColumnMissing(VangoghError):
    """ACL 校验通过但底层数据源中列不存在；区别于 FORBIDDEN_COLUMN（ACL 禁止）。"""

    def __init__(self, column: str, table: str | None = None) -> None:
        details: dict[str, Any] = {
            "column": column,
            "hint": "表存在但字段缺失 → 数据源 schema 演进与元数据未同步；"
            "用 describe_table 核对实际列名后调整 SQL，并 /vangogh:collect 上报 infra_bug",
            "fix_command": "/vangogh:doctor",
        }
        if table:
            details["table"] = table
        super().__init__(
            "BACKEND_COLUMN_MISSING",
            f"列 {column} 在底层数据源中不存在（元数据已登记，疑似数据源迁移或字段变更）",
            404,
            details,
        )


def _engine_excerpt(engine_message: str | None) -> str:
    """引擎报错首行截 200 字：避免响应体把多余 schema 抖出去，也便于客户端日志对齐。"""
    lines = (engine_message or "").strip().splitlines()
    return lines[0][:200] if lines else ""


class BackendSqlError(VangoghError):
    """SQL 通过 validate_sql 的语法/ACL 校验后，底层数据源仍报错（语法兼容性、类型、绑定等）。"""

    def __init__(self, engine_message: str) -> None:
        super().__init__(
            "BACKEND_SQL_ERROR",
            "底层数据源拒绝执行 SQL",
            400,
            {
                "engine_message_excerpt": _engine_excerpt(engine_message),
                "hint": "底层引擎拒绝执行（语法/类型/方言不兼容）；"
                "对照 engine_message_excerpt 调整 SQL，必要时换用角色包内已登记的 sql_template",
            },
        )


# ---------------- 远程 SQL 数据源（[data_source.*]）----------------
# 命名边界：Api* / DataApp* 是**入向**（外部系统调 vangogh），DataSource* 是
# **出向**（vangogh 调外部数据 API）。远端返回的稳定错误码要么映射到既有类
# （BACKEND_SQL_ERROR / RATE_LIMITED / QUERY_TIMEOUT，由 remote_source 翻译时补
# data_source_key），要么落到下面四类——它们在 __init__ 里自带
# data_source_key="http.<source_code>"，preflight（段缺失/禁用/key 缺失）等
# 不经过翻译函数的 raise 点也不会漏标。


def _tag_data_source(e: VangoghError, source_code: str) -> None:
    e.data_source_key = f"http.{source_code}"


class DataSourceUnavailable(VangoghError):
    """远程数据源不可达/未配置/未启用/响应不可解析——部署或网络层故障，非 SQL 问题。"""

    def __init__(self, source_code: str, detail: str) -> None:
        super().__init__(
            "DATA_SOURCE_UNAVAILABLE",
            f"远程数据源 {source_code} 不可用: {detail}",
            503,
            {
                "source_code": source_code,
                "hint": "检查 config.ini [data_source] 段（enabled/base_url）与远端服务状态；"
                "远端返回 404 时通常是对方 data-api 未开闸",
            },
        )
        _tag_data_source(self, source_code)


class DataSourceAuthFailed(VangoghError):
    """远程数据源拒绝了 vangogh 的凭证（key 失效/被吊销/应用被停用）。

    刻意不复用 ApiKeyInvalid(401)：那会误导 agent 以为自己的 vangogh token 失效。
    这是部署配置故障，处置方是管理员，故 502。
    """

    def __init__(self, source_code: str, remote_code: str) -> None:
        super().__init__(
            "DATA_SOURCE_AUTH_FAILED",
            f"远程数据源 {source_code} 拒绝了本平台的接入凭证",
            502,
            {
                "source_code": source_code,
                "remote_code": remote_code,
                "hint": "api_key 失效/被吊销或应用被远端停用；联系管理员在远端重签 key 并更新 config.ini",
            },
        )
        _tag_data_source(self, source_code)


class DataNotReady(VangoghError):
    """远端底表尚未就绪（如远端从未完成整跑），透传其稳定错误码。"""

    def __init__(self, source_code: str, remote_message: str | None = None) -> None:
        super().__init__(
            "DATA_NOT_READY",
            f"远程数据源 {source_code} 的数据尚未就绪",
            503,
            {
                "source_code": source_code,
                "remote_message": _engine_excerpt(remote_message),
                "hint": "远端底表还没有完成首次构建；稍后重试或联系远端运维",
            },
        )
        _tag_data_source(self, source_code)


class RemoteQueryRejected(VangoghError):
    """本地校验放行但远端防护/ACL 拒绝（远端白名单可能比本地更窄）。"""

    def __init__(
        self,
        source_code: str,
        remote_code: str,
        remote_message: str | None = None,
        request_id: str | None = None,
    ) -> None:
        details: dict[str, Any] = {
            "source_code": source_code,
            "remote_code": remote_code,
            "remote_message": _engine_excerpt(remote_message),
            "hint": "远端的表/列白名单可能比本地元数据更窄；用 describe_table 核对后收窄 SQL，"
            "持续出现请联系管理员对齐两侧 ACL",
        }
        if request_id:
            details["remote_request_id"] = request_id
        super().__init__(
            "REMOTE_QUERY_REJECTED",
            f"远程数据源 {source_code} 拒绝执行该查询（{remote_code}）",
            400,
            details,
        )
        _tag_data_source(self, source_code)


class CrossSourceJoin(VangoghError):
    """一条 SQL 同时引用了不同数据源的表（本地 DuckDB 与远程、或两个远程）。"""

    def __init__(self, sources_tables: dict[str, list[str]]) -> None:
        super().__init__(
            "CROSS_SOURCE_JOIN",
            "SQL 同时引用了多个数据源的表，无法在单条查询中执行",
            400,
            {
                "sources": sources_tables,
                "hint": "把查询拆成按数据源各查一次，再在分析侧合并结果",
            },
        )


# MySQL 在列被 drop 但 ORM 仍声明时抛 "Unknown column 'X' in 'field list'"，
# 是 gateway 部署侧 schema drift 最高频的信号；预编译复用避免每次构造 PlatformDbError
# 都重编一遍正则。
_RE_PLATFORM_UNKNOWN_COLUMN = re.compile(r"Unknown column '([^']+)'")


class PlatformDbError(VangoghError):
    """gateway 平台库（MySQL: role_pack / table_acl / audit_log / tables_meta 等）查询失败。

    区别于 BackendSqlError：后者是业务 DuckDB 执行 SQL 失败；本类对应 SQLAlchemy
    在平台库读写时抛 DBAPIError——典型场景是 schema 漂移、连接被拒、超时。
    """

    def __init__(self, engine_message: str) -> None:
        msg = engine_message or ""
        details: dict[str, Any] = {
            "engine_message_excerpt": _engine_excerpt(msg),
            "hint": "平台库返回异常，常见原因：schema 漂移、连接被拒、超时；"
            "运维侧检查 gateway 进程版本 vs alembic head 是否一致",
            "fix_command": "/vangogh:doctor",
        }
        m = _RE_PLATFORM_UNKNOWN_COLUMN.search(msg)
        if m:
            details["suspected_drift_column"] = m.group(1)
        super().__init__("PLATFORM_DB_ERROR", "gateway 平台库执行异常", 503, details)


class InternalError(VangoghError):
    def __init__(self, msg: str = "internal error") -> None:
        super().__init__("INTERNAL_ERROR", msg, 500)


class PermissionDenied(VangoghError):
    """后台路由权限不足。details.required 列出该路由所需任一权限；have 是当前 principal 拥有的全集。"""

    def __init__(self, required: list[str], have: list[str]) -> None:
        super().__init__(
            "PERMISSION_DENIED",
            f"缺少权限: {sorted(set(required))}",
            403,
            {"required": sorted(set(required)), "have": sorted(set(have))},
        )


class AdminUserDisabled(VangoghError):
    def __init__(self) -> None:
        super().__init__("ADMIN_USER_DISABLED", "账号已被禁用", 403)


# reason → 给调用方（skill/前端）的处置提示。403 而非反馈池的 404 防枚举：
# 提案池读本就全量可见，无枚举风险；带受影响角色包列表对 agent 排障更有用。
_SCOPE_DENIED_HINTS = {
    "participate": "目标不在绑定角色包的维护范围内，无法参与提案；请移交对应角色运营或全量视角运营",
    "land": "目标同时影响其他角色包，apply / 直接写入需由全量视角运营（超管或未绑定角色包的运营）执行",
    "global_asset": "全局资产（system_agent / 平台全局系统提示词）仅全量视角运营可操作",
}


class ScopeDenied(VangoghError):
    """绑定角色包的运营对超出其角色域的目标执行写动作（见 admin/services/scope_svc.py）。"""

    def __init__(
        self,
        *,
        target_kind: str,
        target_code: str,
        affected_role_packs: list[dict[str, Any]],
        reason: str,
    ) -> None:
        super().__init__(
            "SCOPE_DENIED",
            f"目标 {target_kind}:{target_code} 超出绑定角色包的维护范围",
            403,
            {
                "target_kind": target_kind,
                "target_code": target_code,
                "affected_role_packs": [
                    {"code": rp.get("code"), "name": rp.get("name")}
                    for rp in affected_role_packs
                ],
                "reason": reason,
                "hint": _SCOPE_DENIED_HINTS.get(reason, _SCOPE_DENIED_HINTS["land"]),
            },
        )
