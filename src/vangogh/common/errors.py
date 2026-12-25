""" 错误码统一定义。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# 错误该由谁处理（写进返回的 error.fix_by，握手说明里教模型按它行事）：
# - model：SQL 或参数有问题，模型按 message / hint 改了就能好
# - user：token 或角色授权问题，要用户本人处理，模型不该换角色绕过
# - ops：数据源、表配置、平台故障，模型改不了，应如实告诉用户
# 以前一个错误码同时装两类情况（例如 FORBIDDEN_STMT 既有「SQL 用了双引号」也有
# 「运营没登记列清单」），模型只能一律放弃或一律重试；现在拆开并逐码标注。
# 不在表里的码（后台接口自己的错误）不带 fix_by。
FIX_BY: dict[str, str] = {
    **dict.fromkeys(
        (
            "BAD_REQUEST", "TOOL_NOT_FOUND", "SQL_PARSE_FAILED", "FORBIDDEN_STMT",
            "FORBIDDEN_FUNC", "FORBIDDEN_TABLE", "FORBIDDEN_COLUMN", "TABLE_NOT_FOUND",
            "COLUMN_NOT_FOUND",
            "CROSS_SOURCE_JOIN", "BACKEND_SQL_ERROR", "QUERY_TIMEOUT", "RATE_LIMITED",
            "RESULT_TOO_LARGE", "REMOTE_QUERY_REJECTED", "TEMPLATE_NOT_FOUND",
            "TEMPLATE_NOT_IN_ROLE", "TEMPLATE_PARAM_INVALID", "TEMPLATE_RENDER_FAILED",
            "PREF_CONFLICT", "PREF_TOO_LARGE",
        ),
        "model",
    ),
    **dict.fromkeys(("TOKEN_INVALID", "ROLE_NOT_GRANTED"), "user"),
    **dict.fromkeys(
        (
            "ROLE_CONFIG_INCOMPLETE", "TABLE_ARCHIVED", "BUSINESS_DB_UNAVAILABLE",
            "BACKEND_TABLE_MISSING", "BACKEND_COLUMN_MISSING", "DATA_SOURCE_UNAVAILABLE",
            "DATA_SOURCE_AUTH_FAILED", "DATA_NOT_READY", "PLATFORM_DB_ERROR",
            "PLATFORM_CONFIG_ERROR", "INTERNAL_ERROR", "TEMPLATE_UNSAFE",
            "TEMPLATE_SCHEMA_REQUIRED", "TEMPLATE_ENGINE_DISABLED",
            "TEMPLATE_IDENTIFIER_WHITELIST_UNAVAILABLE", "ROLE_NO_VERSION",
            "SYSTEM_AGENT_NOT_FOUND",
        ),
        "ops",
    ),
}


def fix_by_of(code: str) -> str | None:
    if code in FIX_BY:
        return FIX_BY[code]
    if code.startswith("FEEDBACK_"):
        return "model"  # 反馈候选格式问题，按提示补齐字段即可
    return None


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
        fix_by = fix_by_of(self.code)
        if fix_by:
            out["fix_by"] = fix_by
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
    def __init__(self, role_code: str, available: list[str] | None = None) -> None:
        details: dict[str, Any] = {"role_code": role_code}
        msg = f"role_code={role_code} 不是当前 token 可用的角色"
        if available is not None:
            details["available_roles"] = available
            msg += "。可用角色：" + ("、".join(available) if available else "无（请联系运营开通）")
        super().__init__("ROLE_NOT_GRANTED", msg, 403, details)


#: 报错里附带的可选项清单上限（可见表、可用模板）：够模型挑，不把几百项抖进上下文
_ERR_LIST_MAX = 50


def _bounded(items: list[str]) -> tuple[list[str], bool]:
    items = sorted(items)
    return items[:_ERR_LIST_MAX], len(items) > _ERR_LIST_MAX


class ForbiddenTable(VangoghError):
    """表不在角色白名单。表名写错 / 表不存在也落这里（ACL 检查在前），所以仍由模型处理：
    先对照可见表改表名；确实需要这张表时交给用户去找运营授权，不能换角色绕过。"""

    def __init__(self, table: str, role_code: str, visible: list[str] | None = None) -> None:
        details: dict[str, Any] = {"table": table, "role_code": role_code}
        msg = (
            f"表 {table} 不在角色 {role_code} 的可查范围。先用 list_tables 核对表名是否写错；"
            "确实需要这张表时请告诉用户找运营授权，不要换角色绕过"
        )
        if visible is not None:
            shown, more = _bounded(visible)
            details["visible_tables"] = shown
            if more:
                details["visible_tables_total"] = len(visible)
            msg += "。可查的表：" + ("、".join(shown) if shown else "无") + ("等" if more else "")
        super().__init__("FORBIDDEN_TABLE", msg, 403, details)


class TemplateNotInRole(VangoghError):
    def __init__(self, template_id: str, role_code: str, available: dict[str, str]) -> None:
        """``available``：模板编号 → 中文名。"""
        shown, more = _bounded(list(available))
        items = [{"id": i, "name": available[i]} for i in shown]
        msg = f"模板 {template_id} 不是角色 {role_code} 的模板。可用模板：" + (
            "、".join(f"{i}（{available[i]}）" if available[i] else i for i in shown) if shown else "无"
        ) + ("等" if more else "")
        super().__init__(
            "TEMPLATE_NOT_IN_ROLE", msg, 403,
            {"template_id": template_id, "role_code": role_code, "available_templates": items},
        )


class ForbiddenColumn(VangoghError):
    def __init__(self, table: str, column: str) -> None:
        super().__init__(
            "FORBIDDEN_COLUMN",
            f"列 {table}.{column} 不允许",
            403,
            {"table": table, "column": column},
        )


_RE_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_RE_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean_engine_text(text: str, limit: int = 200) -> str:
    """去掉终端控制符（sqlglot 用 ANSI 下划线高亮出错位置）和多余空白，截断到 limit。"""
    text = _RE_CTRL.sub(" ", _RE_ANSI.sub("", text or ""))
    return " ".join(text.split())[:limit]


class SqlParseFailed(VangoghError):
    """SQL 写得不合语法。只带出错位置和一小段出错片段，不回显整段 SQL 和终端控制符。"""

    def __init__(
        self,
        detail: str,
        *,
        line: int | None = None,
        col: int | None = None,
        snippet: str | None = None,
    ) -> None:
        reason = clean_engine_text((detail or "").splitlines()[0] if detail else "", 160)
        details: dict[str, Any] = {}
        where = ""
        if line is not None and col is not None:
            details.update(line=line, col=col)
            where = f"（第 {line} 行第 {col} 列附近）"
        if snippet:
            details["snippet"] = clean_engine_text(snippet, 40)
            where += f"：…{details['snippet']}…"
        super().__init__(
            "SQL_PARSE_FAILED", f"SQL 语法有误{where}。{reason}".rstrip("。"), 400, details or None
        )


class ForbiddenStmt(VangoghError):
    """SQL 用了不允许的写法（模型改写即可）。配置问题请用 RoleConfigIncomplete。"""

    def __init__(self, detail: str) -> None:
        super().__init__("FORBIDDEN_STMT", detail, 403)


class RoleConfigIncomplete(VangoghError):
    """角色包或表元数据配置不完整，网关无法安全执行；要运营修配置，模型改 SQL 没用。"""

    def __init__(self, detail: str, *, table: str | None = None) -> None:
        details: dict[str, Any] = {"hint": "这是平台配置问题，请告诉用户联系运营处理，不要换写法重试"}
        if table:
            details["table"] = table
        super().__init__("ROLE_CONFIG_INCOMPLETE", detail, 403, details)


class PlatformConfigError(VangoghError):
    """网关自身配置错误（如数据源方言写错）。"""

    def __init__(self, detail: str) -> None:
        super().__init__("PLATFORM_CONFIG_ERROR", f"平台配置错误：{detail}", 500)


class ResultTooLarge(VangoghError):
    """返回结果超过网关能接收的大小；收窄查询范围或先聚合即可。"""

    def __init__(self, limit_desc: str, *, source_code: str | None = None) -> None:
        details: dict[str, Any] = {"hint": "加过滤条件、减少列，或先聚合再取数"}
        if source_code:
            details["source_code"] = source_code
        super().__init__("RESULT_TOO_LARGE", f"查询结果超过 {limit_desc} 上限", 413, details)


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
                "hint": "大表/全表扫描；收窄过滤条件（先按 dt/日期过滤）或调高业务库的 query_timeout_ms",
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
                "hint": "业务库暂时连不上，属于平台问题；稍后重试，持续出现请联系运营",
            },
        )


# hint 写进 details 是给调用方一眼能用的处置建议：中文一句话，模型可以直接转给用户，
# 客户端自检可以直接打印。hint 里不写具体客户端命令：两套客户端（Claude Code、Codex）
# 的命令名不同，写死一种另一种就照抄出错。


class BackendTableMissing(VangoghError):
    """ACL 校验通过但底层数据源中表不存在；区别于 TABLE_NOT_FOUND（元数据未登记）。"""

    def __init__(self, table: str) -> None:
        super().__init__(
            "BACKEND_TABLE_MISSING",
            f"表 {table} 在底层数据源中不存在（元数据已登记，疑似数据源迁移或表名变更）",
            404,
            {
                "table": table,
                "hint": "平台登记了这张表，但数据源里找不到（可能已迁移或改名）；"
                "告诉用户这张表暂时不可用，并作为平台故障上报",
            },
        )


class ColumnNotFound(VangoghError):
    """SQL 里写了一个平台没登记的列名：多半是列名写错或凭语义拼造，改 SQL 就能好。

    区别于 BACKEND_COLUMN_MISSING（登记过、数据源里却没有，属于平台故障）。
    """

    def __init__(self, column: str, tables: list[str]) -> None:
        super().__init__(
            "COLUMN_NOT_FOUND",
            f"列 {column} 不存在：{'、'.join(tables)} 的字段里没有它",
            400,
            {
                "column": column,
                "tables": tables,
                "hint": "列名写错了或是凭语义拼出来的；先用 describe_table 查看真实列名，再改 SQL 重试",
            },
        )


class BackendColumnMissing(VangoghError):
    """ACL 校验通过但底层数据源中列不存在；区别于 FORBIDDEN_COLUMN（ACL 禁止）。"""

    def __init__(self, column: str, table: str | None = None) -> None:
        details: dict[str, Any] = {
            "column": column,
            "hint": "平台登记了这个列，但数据源里没有（表结构变了还没同步）；"
            "可先去掉这个列重试，并作为平台故障上报",
        }
        if table:
            details["table"] = table
        super().__init__(
            "BACKEND_COLUMN_MISSING",
            f"列 {column} 在底层数据源中不存在（元数据已登记，疑似数据源迁移或字段变更）",
            404,
            details,
        )


def engine_excerpt(engine_message: str | None) -> str:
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
                "engine_message_excerpt": engine_excerpt(engine_message),
                "hint": "底层引擎拒绝执行（语法/类型/方言不兼容，本地业务库用哪种方言见服务说明）；"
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
                "remote_message": engine_excerpt(remote_message),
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
            "remote_message": engine_excerpt(remote_message),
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
    """一条 SQL 同时引用了不同数据源的表（本地业务库与远程、或两个远程）。"""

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

    区别于 BackendSqlError：后者是业务库执行 SQL 失败；本类对应 SQLAlchemy
    在平台库读写时抛 DBAPIError——典型场景是 schema 漂移、连接被拒、超时。
    """

    def __init__(self, engine_message: str) -> None:
        msg = engine_message or ""
        details: dict[str, Any] = {
            "engine_message_excerpt": engine_excerpt(msg),
            "hint": "平台库返回异常（常见原因：版本与库结构不一致、连接被拒、超时），"
            "属于平台问题；运维检查 gateway 版本与 alembic head 是否一致",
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
    "not_owner": "该提案尚无角色归属，且不是由你创建、也不来自本角色的素材；请移交提案创建人或全量视角运营处理",
    "role_pack_action": "角色运营在本角色包上只能组装版本、保存草稿、设为发布中；其余动作需由全量视角运营执行",
    "acl_expand": "新版本的表范围超出本角色当前已发布版本（新增了表、放开了禁查列或改了行过滤）；扩大取数范围的版本需由全量视角运营 apply 并发布",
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
        extra: dict[str, Any] | None = None,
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
                **(extra or {}),
            },
        )
