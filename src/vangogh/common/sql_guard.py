"""SQL AST 白名单校验 + 受限表重写。

只接受 SELECT / WITH...SELECT；逐条收集表/列引用并交给 RoleACL 校验；
强制注入 LIMIT；禁用危险函数与系统库。

列/行级数据范围由检查层（``validate_sql`` 的列 ACL 段）与重写层
（:func:`_rewrite_restricted_tables`）两层共同保证，分工与取舍见后者的 docstring。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import cast

import sqlglot
from sqlglot import expressions as exp
from sqlglot.dialects.dialect import Dialect, rename_func
from sqlglot.dialects.mysql import MySQL
from sqlglot.tokens import TokenType

from vangogh.common.errors import (
    ForbiddenColumn,
    ForbiddenFunc,
    ForbiddenStmt,
    ForbiddenTable,
    PlatformConfigError,
    RoleConfigIncomplete,
    SqlParseFailed,
    VangoghError,
)

#: 探查结构 / 执行计划的语句：不是写入，拒绝时要指给模型正确的工具，而不是说「写入语句」。
_INTROSPECT_KEYWORDS = ("SHOW", "DESCRIBE", "DESC", "EXPLAIN")
_LEADING_KEYWORD = re.compile(r"\s*(?:(?:/\*.*?\*/|--[^\n]*|#[^\n]*)\s*)*([A-Za-z]+)", re.S)


def _forbidden_root_message(sql: str, tree: exp.Expression) -> str:
    # 关键字取原文首词：sqlglot 把 EXPLAIN 也解析成 Describe，按节点类型命名会报错成 DESCRIBE
    m = _LEADING_KEYWORD.match(sql)
    keyword = m.group(1).upper() if m else ""
    if keyword in _INTROSPECT_KEYWORDS:
        return (
            f"不支持 {keyword}：看有哪些表请调 list_tables，看列名和类型请调 describe_table；"
            "SQL 只能是 SELECT"
        )
    return f"只允许 SELECT 查询，不能执行 {type(tree).__name__.upper()} 这类写入、修改或管理语句"


# 策略：黑名单根类型 + 黑名单函数；其余 read-only 查询形状一律放行，避免每出
# 一种新 query 节点（PIVOT/QUALIFY/FROM-first/RECURSIVE…）都回头打补丁。
# 两种执行端共用本黑名单：本地业务库（DuckDB 只读挂载或 MySQL 只读账号 + 只读会话是第二道防线）
# 与 DuckDB 方言的远程源。ATTACH / COPY TO / INSTALL / PRAGMA / KILL 等
# 副作用命令不一定"写本库"，只读拦不住，必须靠本黑名单。
FORBIDDEN_ROOT_TYPES: tuple[type[exp.Expression], ...] = (
    # DML / DDL
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.TruncateTable,
    exp.Drop,
    exp.Alter,
    exp.Create,
    exp.Merge,
    # DuckDB 副作用
    exp.Attach,
    exp.Detach,
    exp.Copy,
    exp.Install,
    exp.Set,
    exp.Pragma,
    exp.Use,
    exp.Comment,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    # 元数据（已有 list_tables / describe_table 走 ACL）
    exp.Show,
    exp.Describe,
    # MySQL：KILL [QUERY] <id> 可中断他人查询（只读账号也能 KILL 同账号线程）
    exp.Kill,
    # sqlglot 的"未知 SQL"兜底节点：LOAD / VACUUM / EXPLAIN / RESET / EXPORT|IMPORT
    # DATABASE 等都落这里。放行 Command 等于把任意未来 DuckDB 命令暴露给客户端，
    # 故必须拦——代价是 EXPLAIN 也被拦，需要时另开专用通道。
    exp.Command,
)

# 嵌在 SELECT 里的函数调用：read_csv / read_parquet / read_json 等接受文件路径或 URL，
# 整体根仍是 exp.Select，read-only 也不挡（读外部资源而非写 DB）。
# 注意别名与新增面：DuckDB 升级后需审查 duckdb_functions() 里新出现的文件/外部资源
# 读取函数（*_scan / read_* / sniff_*），及时补录。
FORBIDDEN_FUNCS = {
    "SLEEP",
    "BENCHMARK",
    "GET_LOCK",
    "RELEASE_LOCK",
    "LOAD_FILE",
    "READ_CSV",
    "READ_CSV_AUTO",
    "READ_PARQUET",
    "PARQUET_SCAN",  # read_parquet 别名
    "READ_JSON",
    "READ_JSON_AUTO",
    "READ_JSON_OBJECTS",
    "READ_NDJSON",
    "READ_NDJSON_AUTO",
    "READ_NDJSON_OBJECTS",
    "READ_BLOB",
    "READ_TEXT",
    "READ_XLSX",
    "SNIFF_CSV",
    "GLOB",
    "QUERY",
    "QUERY_TABLE",
    # MySQL：锁 / 复制等待（可长时间占住连接）、连接号（配合 KILL 定位线程）
    "IS_FREE_LOCK",
    "IS_USED_LOCK",
    "RELEASE_ALL_LOCKS",
    "MASTER_POS_WAIT",
    "SOURCE_POS_WAIT",
    "WAIT_FOR_EXECUTED_GTID_SET",
    "WAIT_UNTIL_SQL_THREAD_AFTER_GTIDS",
    "CONNECTION_ID",
}

SYSTEM_SCHEMAS = {
    # MySQL 系统库
    "information_schema",
    "mysql",
    "performance_schema",
    "sys",
    # DuckDB 内置 schema（远程 DuckDB 方言源）；用户库默认 schema 是 main，不在禁列
    "pg_catalog",
    "system",
    "temp",
}

BUSINESS_DIALECT = "mysql"
"""MySQL 业务库的方言名：等于它时启用双引号、库名前缀等 MySQL 专属规则。

本地业务库实际用哪种方言由 ``business_store.dialect()`` 决定；用 DuckDB 时走 DuckDB 规则。

实际解析 / 生成用的是 :class:`_BusinessMySQL`（见 :func:`_sqlglot_dialect`）。"""


class _BusinessMySQL(MySQL):
    """修正 sqlglot MySQL 方言里会让结果静默出错的往返改写。

    守卫会把 SQL 解析成 AST 再生成回去（注入 LIMIT、重写受限表），所以 sqlglot 对某个
    MySQL 写法"解析成 A、生成成 B"时，引擎执行的就是 B。下列偏差都实测过：

    * ``a DIV b`` → ``CAST(a / b AS SIGNED)``：CAST 四舍五入，``5 DIV 2`` 得 3（应为 2）。
    * ``VAR_SAMP(x)`` → ``VARIANCE(x)``：MySQL 的 VARIANCE 是**总体**方差，样本方差被静默
      换成总体方差（显著性检验会偏）；``VAR_POP(x)`` → 不存在的 ``VARIANCE_POP``。
      连带修解析：MySQL 的 ``VARIANCE`` 本是总体方差，sqlglot 却解析成样本方差节点。
    * ``GROUP BY a WITH ROLLUP LIMIT 10``：``LIMIT`` 被当成第二个分组列，解析失败。
      ``LIMIT`` 在 MySQL 是保留字、不可能是裸标识符，从标识符 token 里去掉即可。
    """

    class Parser(MySQL.Parser):
        FUNCTIONS = {**MySQL.Parser.FUNCTIONS, "VARIANCE": exp.VariancePop.from_arg_list}
        ID_VAR_TOKENS = MySQL.Parser.ID_VAR_TOKENS - {TokenType.LIMIT}
        TABLE_ALIAS_TOKENS = MySQL.Parser.TABLE_ALIAS_TOKENS - {TokenType.LIMIT}
        ALIAS_TOKENS = MySQL.Parser.ALIAS_TOKENS - {TokenType.LIMIT}
        COLON_PLACEHOLDER_TOKENS = MySQL.Parser.COLON_PLACEHOLDER_TOKENS - {TokenType.LIMIT}

    class Generator(MySQL.Generator):
        TRANSFORMS = {
            **MySQL.Generator.TRANSFORMS,
            exp.IntDiv: lambda self, e: self.binary(e, "DIV"),
            exp.Variance: rename_func("VAR_SAMP"),
            exp.VariancePop: rename_func("VAR_POP"),
        }


_BUSINESS_SQLGLOT_DIALECT = _BusinessMySQL()


def _sqlglot_dialect(dialect: str) -> Dialect:
    """方言名 → sqlglot 方言实例；本地业务库用修正版，远程源用 sqlglot 原生方言。"""
    if dialect == BUSINESS_DIALECT:
        return _BUSINESS_SQLGLOT_DIALECT
    try:
        return Dialect.get_or_raise(dialect)
    except ValueError as e:
        # 方言名来自数据源配置，不是调用方 SQL 的问题
        raise PlatformConfigError(f"未知的 SQL 方言 {dialect!r}") from e

# 出现在 SELECT 内部即拒绝的节点（与方言无关）：
# - Into：``SELECT ... INTO @v / INTO t``——sqlglot 会把它重新生成为 CREATE TABLE ... AS，
#   改写后的 SQL 与原意都是写操作；
# - Lock：``FOR UPDATE`` / ``FOR SHARE`` 锁定读，只读查询不需要，且会占锁。
_FORBIDDEN_INNER_NODES: tuple[tuple[type[exp.Expression], str], ...] = (
    (exp.Into, "禁止 SELECT ... INTO"),
    (exp.Lock, "禁止锁定读（FOR UPDATE / FOR SHARE）"),
)

# 仅 MySQL 方言拒绝的节点：会话 / 用户变量读写（``@@sql_mode``、``@x := 1``）。
# DuckDB 方言里同类 AST 节点另有合法含义（如 ``$1`` 参数、struct 字面量的 ``:=``），不套用。
_MYSQL_FORBIDDEN_INNER_NODES: tuple[tuple[type[exp.Expression], str], ...] = (
    (exp.SessionParameter, "禁止读取系统变量（@@...）"),
    (exp.Parameter, "禁止使用用户变量（@...）"),
    (exp.PropertyEQ, "禁止变量赋值（:=）"),
)


DENY_PREFIX = "!"
"""列策略条目的禁查前缀。黑名单语义的唯一约定点，勿在别处写字面量 "!"。"""


def is_column_policy_entry(entry: str) -> bool:
    """该条目在黑名单语义下是否**有意义**：``"!列名"``（禁查）或 ``"*"``（历史通配）。

    返回 False 的是正向列名——它们不构成任何限制，写的人几乎总以为自己在收窄权限。
    """
    return entry == "*" or entry.startswith(DENY_PREFIX)


def to_deny_entry(column: str) -> str:
    """列名 → 禁查条目。已带前缀的原样返回，便于调用方混传。"""
    return column if column.startswith(DENY_PREFIX) else f"{DENY_PREFIX}{column}"


def strip_legacy_allowlist(cols: list[str] | None) -> tuple[list[str], list[str]]:
    """把列策略拆成 (有意义的条目, 应丢弃的正向列名残留)。

    2026-05 语义从白名单翻转成黑名单时，存量 manifest 里留下了大量正向列清单。
    它们不生效（``parse_denied_columns`` 只认 ``!`` 前缀），但会让人误以为是一份
    经过挑选的可见列白名单。读取存量配置的路径用它剥离，写入路径用它告警。
    """
    kept = [c for c in (cols or []) if isinstance(c, str) and is_column_policy_entry(c)]
    dropped = [
        c for c in (cols or []) if not (isinstance(c, str) and is_column_policy_entry(c))
    ]
    return kept, dropped


def parse_denied_columns(cols: list[str] | None) -> set[str]:
    """从列策略列表解析禁列集合：仅 "!col" 形式的条目表示禁查。

    黑名单语义的唯一解析点，供 sql_guard 列校验、describe_table、角色包
    tables_md 组装等处复用，避免 "!" 约定散落多处。
    """
    if not cols:
        return set()
    return {
        c[len(DENY_PREFIX) :]
        for c in cols
        if isinstance(c, str) and c.startswith(DENY_PREFIX)
    }


@dataclass(frozen=True)
class RoleACL:
    """单角色生效的 ACL。

    从 table_acl 表加载后传入 validate_sql；
    allowed_tables 为空表示该角色无任何可见表。
    """

    role_code: str
    # table_name -> 列策略（黑名单语义）：
    #   普通列名 / "*" / 空列表 → 不限制（默认全列可查）；
    #   "!col" 形式的条目 → 该列禁查。
    # 即：授权了某表即默认可查其全部列，除非显式用 "!col" 禁止个别列。
    allowed_tables: dict[str, list[str]] = field(default_factory=dict)
    # table_name -> row_filter_sql 片段（**静态** SQL 条件，如 "dept_id = 1"；
    # 不支持按调用者取值的占位符，见）
    row_filters: dict[str, str] = field(default_factory=dict)
    # 派生缓存，由 __post_init__ 填充；不参与构造、比较与 repr
    _denied: dict[str, set[str]] = field(
        init=False, repr=False, compare=False, default_factory=dict
    )

    def __post_init__(self) -> None:
        # 禁列集预解析一次：denied_columns 在热路径上被调用 O(列引用数 + 表引用数) 次，
        # 每次重扫 allowed_tables 的列表在长 ACL 上是可观的重复开销（实测 205 条目的
        # 历史 ACL 单次 11us）。frozen dataclass 只能用 object.__setattr__ 写入。
        object.__setattr__(
            self,
            "_denied",
            {t: parse_denied_columns(cols) for t, cols in self.allowed_tables.items()},
        )

    def table_allowed(self, table: str) -> bool:
        return table in self.allowed_tables

    def denied_columns(self, table: str) -> set[str]:
        """该表被显式禁查的列集合（"!col" 条目）。无表或无禁列时为空集。"""
        return self._denied.get(table, set())

    def has_restrictions(self) -> bool:
        """本角色是否配了任何禁列或行过滤。

        取数链路用它在**解析 SQL 之前**决定要不要为重写层准备表元数据——绝大多数角色
        两者皆无，这一问让它们完全绕开列清单查询与重写遍历。
        """
        return bool(self.row_filters) or any(self._denied.values())

    def column_allowed(self, table: str, column: str) -> bool:
        """按**原始**配置判断，不与真实列取交集。

        取数链路请用 :func:`effective_denied_columns`——陈旧禁列在那里会退化为 no-op，
        与重写层保持一致；本方法只反映"运营配了什么"。
        """
        # 黑名单语义：默认全列可查；仅当列被显式 "!col" 标记时才禁止。
        if table not in self.allowed_tables:
            return False
        return column not in self.denied_columns(table)


@dataclass
class GuardResult:
    sql: str  # 规范化、注入 LIMIT 后的最终可执行 SQL
    tables: list[str]
    # LIMIT 透明度：调用方可据此判断结果是否被截断 / 是否被自动加 LIMIT。
    # 默认 False / 0 是为了兼容已存在的构造点（不指定即视为未自动处理）。
    auto_limit_applied: bool = False  # 调用方未带 LIMIT 时由网关自动注入
    auto_limit_truncated: bool = False  # 调用方带的 LIMIT 超过 max_rows 被向下截断
    effective_limit: int = 0  # 最终下发到引擎的 LIMIT 值（始终≥0；0 表示无法解析）


def _normalize(name: str | None) -> str:
    # 去除 MySQL/双引号标识符两侧的反引号和引号，统一比对
    if name is None:
        return ""
    return name.strip("`\"").strip()


def _cte_names(tree: exp.Expression) -> set[str]:
    """查询里定义的 CTE 名。

    CTE 别名在 AST 中同样以 ``exp.Table`` 出现，不排除就会被当成真实表——表 ACL 会误拦，
    重写层会去裁一个并不存在的底表。"哪些 exp.Table 是 CTE"是两层共用的边界，只此一份。
    """
    return {_normalize(c.alias_or_name) for c in tree.find_all(exp.CTE) if c.alias_or_name}


def _collect_table_refs(tree: exp.Expression) -> list[tuple[str, str]]:
    """遍历 AST 提取所有真实表引用 (db, table)，跳过 CTE 别名。"""
    refs: list[tuple[str, str]] = []
    cte_names = _cte_names(tree)
    for t in tree.find_all(exp.Table):
        name = _normalize(t.name)
        if not name:
            continue
        if name in cte_names:
            continue
        db = _normalize(t.args.get("db").name) if t.args.get("db") else ""
        refs.append((db, name))
    return refs


def _table_aliases(tree: exp.Expression) -> dict[str, set[str]]:
    """表别名 → 它可能指向的真实表名（``FROM ads_order o`` 的 ``o`` → ``{ads_order}``）。

    没有这份映射，``SELECT o.gmv FROM ads_order o``——LLM 最常写的形态——在列 ACL 检查层
    是判不出归属的，只能落到重写层靠引擎报错兜底，错误信息还得反向翻译。有了它，检查层
    能在**执行前**精确抛出 FORBIDDEN_COLUMN，远程数据源上同样成立（那条路上引擎报错的
    回译是失效的）。

    值是集合而非单值：同一个别名在不同作用域可以指向不同表（``(SELECT ... FROM a x)
    JOIN (SELECT ... FROM b x)``）。本函数不做作用域解析，调用方按"在所有候选表上都是
    禁列才拒绝"的口径使用，宁可漏判交给重写层，也不误伤合法查询。
    """
    cte_names = _cte_names(tree)
    out: dict[str, set[str]] = {}
    for t in tree.find_all(exp.Table):
        name = _normalize(t.name)
        alias = _normalize(t.alias)
        if not name or not alias or name in cte_names or alias in cte_names:
            continue
        out.setdefault(alias, set()).add(name)
    return out


def _collect_column_refs(tree: exp.Expression) -> list[tuple[str, str]]:
    """提取所有显式列引用 (table_prefix, col)，table_prefix 为空表示未限定。"""
    out: list[tuple[str, str]] = []
    for c in tree.find_all(exp.Column):
        col = _normalize(c.name)
        tbl = _normalize(c.table) if c.table else ""
        out.append((tbl, col))
    return out


def _collect_output_aliases(tree: exp.Expression) -> set[str]:
    """收集查询中定义的输出别名（如 `MAX(x) AS last_order_dt` 的 last_order_dt）。

    这类别名在 ORDER BY / GROUP BY / HAVING 或外层查询中会以**无前缀的
    exp.Column** 形式再次出现，但它们并非真实表列，不应参与列 ACL 校验
    （否则 `SELECT MAX(c) AS a FROM t ORDER BY a` 会把 a 误判为禁用列）。
    其底层真实列在别名定义处（AS 左侧表达式内）已被 _collect_column_refs
    单独收集并校验，故跳过别名本身不会放过越权列。

    注意：表别名（`FROM t AS l`）是 exp.TableAlias，不会被 exp.Alias 命中，
    因此这里只收集列/表达式输出别名。
    """
    return {_normalize(a.alias) for a in tree.find_all(exp.Alias) if a.alias}


def _resolve_default_table(refs: list[tuple[str, str]]) -> str | None:
    """单表查询时确定无前缀列的归属表，多表 JOIN 时返回 None 跳过严格校验。

    如 `SELECT name FROM users` 中 name 无前缀，需靠此函数推断归属 users。
    入参复用 ``_collect_table_refs`` 的结果——它已经做完了去 CTE 与 normalize。
    """
    uniq = list(dict.fromkeys(t for _db, t in refs))
    return uniq[0] if len(uniq) == 1 else None


def _single_statement_tokens(sql: str, dialect: str) -> tuple[Dialect, list]:
    """分词并确认只有一条语句（返回方言与去掉末尾分号的 token 流）。"""
    d = _sqlglot_dialect(dialect)
    try:
        # 只分一次词：分号检查与 parser 用同一份 token 流
        tokens = d.tokenize(sql)
    except sqlglot.errors.TokenError as e:
        raise SqlParseFailed(str(e)) from e
    # 末尾分号（含 "; ;"、"; -- 注释"，注释不产生 token）是语句结束符，不算第二条
    while tokens and tokens[-1].token_type == TokenType.SEMICOLON:
        tokens.pop()
    if not tokens:
        raise SqlParseFailed("SQL 是空的")
    if any(t.token_type == TokenType.SEMICOLON for t in tokens):
        raise ForbiddenStmt("禁止多语句：一次只能执行一条 SQL，请拆成多次查询")
    return d, tokens


def _parse_failed(e: sqlglot.errors.ParseError) -> SqlParseFailed:
    """sqlglot 报错 → 只留原因、行列位置和出错片段（原文带 ANSI 高亮和整段 SQL）。"""
    info = e.errors[0] if getattr(e, "errors", None) else {}
    snippet = (info.get("start_context") or "")[-25:] + (info.get("highlight") or "")
    return SqlParseFailed(
        info.get("description") or str(e),
        line=info.get("line"),
        col=info.get("col"),
        snippet=snippet or None,
    )


def _reject_double_quoted(
    sql: str, tokens: list, what: str, error: type[VangoghError] = ForbiddenStmt,
) -> None:
    """MySQL 方言下拒绝双引号字面量。

    DuckDB 习惯里 ``"col"`` 是列名，MySQL 默认（未开 ANSI_QUOTES）把它当字符串：
    ``SELECT "city_level" … GROUP BY "city_level"`` 不报错，静默返回常量——结果全错
    且没有任何信号。agent 与存量资产都有大量 DuckDB 习惯，只能在词法层 fail-closed。

    唯一放行 ``AS "别名"``：MySQL 把它当别名，语义与 DuckDB 一致、不会算错。
    ``error`` 由调用方按来源决定：调用方写的 SQL 是 FORBIDDEN_STMT，运营配的片段是配置问题。
    """
    for i, tok in enumerate(tokens):
        if tok.token_type == TokenType.STRING and sql[tok.start] == '"':
            if i and tokens[i - 1].token_type == TokenType.ALIAS:
                continue
            raise error(
                f"{what}含双引号 {sql[tok.start:tok.end + 1]}：本地业务库是 MySQL 方言，"
                "双引号是字符串而不是列名，会静默算错。列名 / 别名用反引号 `col`，字符串用单引号 'x'"
            )


def reject_multi_statement(sql: str, dialect: str = BUSINESS_DIALECT) -> None:
    """只做"恰好一条语句"的词法检查，不解析语义（admin 临时查询通道用）。"""
    _single_statement_tokens(sql, dialect)


def _parse_single_statement(
    sql: str, dialect: str, *, reject_double_quotes: bool = False
) -> exp.Expression:
    """解析出**恰好一条** SELECT 语句，否则抛对应的 VangoghError。

    `validate_sql` 与 `extract_table_names` 共用这道前置闸门。分号检查刻意早于 parse：
    sqlglot 对 "SELECT 1; DROP TABLE x" 可能只返回第一条，这是防御纵深的第一道闸。
    分号按词法 token 判断而非裸子串：字符串字面量 / 引号标识符 / 注释里的 ';'
    （如 ``string_agg(col, ';')``）不是语句分隔符，不应误拦。
    两个入口共用一份实现，才不会出现"一个入口认为是单语句、另一个不认"的分歧。
    """
    d, tokens = _single_statement_tokens(sql, dialect)
    if reject_double_quotes:
        _reject_double_quoted(sql, tokens, "SQL ")
    try:
        parsed = d.parser().parse(tokens, sql)
    except sqlglot.errors.ParseError as e:
        raise _parse_failed(e) from e
    stmts = [p for p in parsed if p is not None]
    if len(stmts) != 1:  # 分号已在上面拦过，这里只是防御纵深
        raise ForbiddenStmt("禁止多语句：一次只能执行一条 SQL，请拆成多次查询")
    return cast(exp.Expression, stmts[0])


def extract_table_names(sql: str, dialect: str = BUSINESS_DIALECT) -> list[str]:
    """只解析出真实表名（跳过 CTE 别名），不做任何 ACL 校验。

    存在意义：``run_guarded_select`` 需要在调 :func:`validate_sql` **之前**拿到表元数据
    （重写层要用 ``columns_json`` 给禁列取交集），而表名只能从 SQL 里解析。这里做一次
    轻量 parse，把结果喂给 ``load_tables_meta``，避免为了拿列清单而把 validate_sql 跑两遍。

    解析失败照样抛 ``SqlParseFailed``，与 validate_sql 的首道闸门口径一致。
    """
    tree = _parse_single_statement(sql, dialect)
    return list(dict.fromkeys(t for _db, t in _collect_table_refs(tree)))


def effective_denied_columns(
    role_acl: RoleACL, table: str, columns_by_table: dict[str, set[str]] | None
) -> set[str]:
    """该表**实际会被执行**的禁列——检查层与重写层必须读同一份。

    与真实列取交集，是因为裁掉一个不存在的列会让引擎报错（DuckDB ``EXCLUDE`` 报 BinderException），
    数仓改个列名就会让该角色的所有查询一起失败（详见 :func:`_rewrite_restricted_tables`）。
    但交集只能在**确知真实列**时做：

    * ``columns_by_table is None``——调用方没提供列清单，无从判断，不取交集；
    * 该表不在 ``columns_by_table`` 里——表元数据未登记，同样不取交集。

    两种"不知道"都 fail-closed 地保留原始禁列。反过来（当成空集）会让禁列被静默交集掉、
    该表零防护且无任何报错，那正是这次改动要消灭的失效形态。

    两层若各算各的，同一个陈旧禁列会出现"无前缀写法被拒、带别名写法放行"的分裂，
    所以这个函数是唯一算法。
    """
    denied = role_acl.denied_columns(table)
    if not denied or columns_by_table is None:
        return denied
    real_cols = columns_by_table.get(table)
    # 空集同样按"不知道"处理：columns_json 登记成 [] 时交集会把禁列全部抹掉
    return denied & real_cols if real_cols else denied


def _parse_row_filter(row_filter: str, dialect: str) -> exp.Expression:
    """解析行过滤片段；MySQL 方言下拒绝双引号。

    存量行过滤按 DuckDB 写，``"col" = 'x'`` 里的双引号是标识符；MySQL 默认把双引号当
    字符串，同一片段会静默变成常量比较——``<>`` / ``NOT IN`` 形态恒真，过滤整体失效。
    无法判断原意，只能 fail-closed 拒绝，由运营改成反引号。
    """
    d = _sqlglot_dialect(dialect)
    if dialect == BUSINESS_DIALECT:
        # 行过滤是运营配的，不是调用方写的 SQL；报配置问题，免得模型反复改写自己的 SQL
        _reject_double_quoted(
            row_filter, d.tokenize(row_filter), "角色包的行过滤条件", RoleConfigIncomplete,
        )
    return sqlglot.parse_one(row_filter, dialect=d)


def _rewrite_restricted_tables(
    tree: exp.Expression,
    role_acl: RoleACL,
    columns_by_table: dict[str, set[str]] | None,
    dialect: str,
    ordered_columns_by_table: dict[str, list[str]] | None = None,
) -> None:
    """把受限表的**每个引用点**就地替换成已裁列 + 已过滤的内联子查询。

    ``FROM t`` → ``FROM (SELECT <裁掉禁列后的列> FROM t WHERE 行过滤) AS t``

    "裁列"按方言二选一：

    * DuckDB 方言（远程 DuckDB 源）：``SELECT * EXCLUDE (禁列...)``——不依赖列清单，
      远端动态新增的列（如按类别展开的 ``c_N``）天然可见；
    * 其它方言（本地业务库 MySQL）：没有 ``* EXCLUDE``，按 ``ordered_columns_by_table``
      展开成**显式列清单**。该表没有登记列清单时无从安全裁列，**fail-closed 拒绝**查询，
      而不是退回 ``SELECT *`` 把禁列放出去。

    ## 为什么要有这一层（而不是只靠列 ACL 检查）

    检查层（本文件的列 ACL 段）能解真实表名与表别名，但"多表 JOIN 且列无前缀"、
    派生表输出列（``(SELECT ...) s`` 的 ``s.col``）这些形态仍判不出归属，只能跳过——
    那是一个可绕过点，UNION 形态同样穿得过去。重写层不做归属推断：
    被禁的列在子查询的输出里**根本不存在**，怎么 JOIN、怎么嵌套、怎么 UNION 都拿不到，
    由引擎直接拒绝（列不存在）。

    两层刻意并存、各司其职：**检查层管报错友好**（显式引用禁列时抛 FORBIDDEN_COLUMN，
    agent 一看就知道别再试了），**重写层管真的拦住**（兜住检查层判不出的那些形态，
    代价是错误信息退化成 Binder Error，由 business_db 的错误映射补回来）。

    ## 三条边界都是实测出来的，勿凭直觉简化（DuckDB ``EXCLUDE`` 路径；MySQL 显式列清单路径
    ## 的对应处理：不存在的列同样先与真实列取交集，排空 / 无列清单直接 fail-closed 拒绝）

    * ``EXCLUDE`` 一个**不存在**的列 → ``BinderException``，会让该角色的所有查询一起失败。
      所以禁列必须与 ``columns_by_table`` 取交集：数仓把列改名后，残留的 ``!旧列名``
      退化为 no-op 而不是炸库。代价是它会静默失效，靠审计的 stale_denies 扫描发现。
    * ``EXCLUDE`` 排掉**全部**列 → ``SELECT list is empty``。这种配置在 compose 期就被拦，
      这里不额外处理（真漏过来也只是这一个角色查不了这张表，不构成越权）。
    * ``EXCLUDE ()`` 空括号是**语法错误**。所以禁列交集为空且无行过滤时必须原样不动，
      连子查询都不包——这同时也是"无限制的角色 SQL 逐字节不变"这条零开销保证的来源。

    有效禁列的算法见 :func:`effective_denied_columns`——检查层与本层共用同一份。

    残余的引擎依赖：本层拦下的禁列靠引擎报错 + 正则识别 + 按 ACL 反推才能还原成
    ``FORBIDDEN_COLUMN``（见 ``query_service._reclassify_denied_column``），三个关节都
    依赖本地业务库的报错文案，远程源上直接失效。
    别名形态已由检查层的 :func:`_table_aliases` 静态接管，剩下的是**派生表输出列**（``(SELECT ...) s`` 的 ``s.col``）——要静态判定
    它得做列级溯源（子查询输出列 → 底表列），那是另一件事。
    """
    if not role_acl.has_restrictions():
        return  # 绝大多数角色走这里：不遍历、不复制、SQL 逐字节不动
    cte_names = _cte_names(tree)
    for tb in list(tree.find_all(exp.Table)):
        name = _normalize(tb.name)
        if not name or name in cte_names:
            continue
        denied = effective_denied_columns(role_acl, name, columns_by_table)
        row_filter = role_acl.row_filters.get(name)
        if not denied and not row_filter:
            continue

        # 别名必须保留，否则 `o.channel` 这类带前缀的引用会在重写后找不到源。
        # 原表无别名时用表名本身当别名，让无前缀引用同样继续成立。
        alias = _normalize(tb.alias) or name

        # copy 整个表节点再清掉别名：db / catalog 限定名原样保留，不必逐段重拼
        source = tb.copy()
        source.set("alias", None)

        if not denied:
            projection: list[exp.Expression] = [exp.Star()]
        elif dialect == "duckdb":  # 只有 DuckDB 支持 * EXCLUDE
            projection = [exp.Star(except_=[exp.column(c) for c in sorted(denied)])]
        else:
            ordered = (ordered_columns_by_table or {}).get(name)
            if not ordered:
                raise RoleConfigIncomplete(
                    f"表 {name} 配有禁查列但未登记列清单（tables_meta.columns_json），"
                    "无法安全裁列；需要运营补登表结构",
                    table=name,
                )
            projection = [
                exp.column(exp.to_identifier(c, quoted=True))
                for c in ordered
                if c not in denied
            ]
            if not projection:
                raise RoleConfigIncomplete(
                    f"表 {name} 的全部列都被禁查，当前角色实际查不了这张表；需要运营调整权限配置",
                    table=name,
                )
        inner = exp.Select().select(*projection).from_(source)
        if row_filter:
            inner = inner.where(_parse_row_filter(row_filter, dialect))

        tb.replace(
            exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier(alias)))
        )


def count_rewrite(sql: str, dialect: str = BUSINESS_DIALECT) -> tuple[str | None, bool]:
    """给已过守卫的 SQL 生成「总行数」查询，并看最外层有没有 ORDER BY。

    返回 ``(count_sql, has_order)``：count_sql 是去掉最外层 LIMIT/OFFSET 后包一层
    ``SELECT COUNT(*) FROM (...) AS _vangogh_cnt``；顶层不是 SELECT / 集合运算时为 None。
    输入必须是 ``validate_sql`` 产出的 SQL（ACL 改写已完成），去掉 LIMIT 不会放宽权限。
    """
    d = _sqlglot_dialect(dialect)
    tree = sqlglot.parse_one(sql, dialect=d)
    sel = tree.this if isinstance(tree, exp.With) else tree
    if not isinstance(sel, (exp.Select, exp.SetOperation)):
        return None, False
    has_order = sel.args.get("order") is not None
    sel.set("limit", None)
    sel.set("offset", None)
    count = exp.select(exp.Count(this=exp.Star())).from_(tree.subquery("_vangogh_cnt"))
    return count.sql(dialect=d), has_order


def _enforce_limit(
    sql: str, default: int, max_rows: int, dialect: str = BUSINESS_DIALECT
) -> tuple[str, bool, bool, int]:
    """对最外层 SELECT 注入或截断 LIMIT，防止全表扫描打穿业务库。

    返回 (final_sql, auto_applied, auto_truncated, effective_limit)：
      - auto_applied=True：原 SQL 没有 LIMIT，由网关注入
      - auto_truncated=True：原 SQL 自带 LIMIT 但超过 max_rows，被向下截断
      - effective_limit：最终下发到引擎的 LIMIT 值（0 表示未能解析，例如非 SELECT 顶层）

    仅修改最外层——子查询/CTE 内部 LIMIT 由业务自决，不干预。
    """
    d = _sqlglot_dialect(dialect)
    tree = sqlglot.parse_one(sql, dialect=d)
    if isinstance(tree, exp.With):
        sel = tree.this
    elif isinstance(tree, (exp.Select, exp.SetOperation)):
        sel = tree
    else:
        return sql, False, False, 0

    limit = sel.args.get("limit")
    auto_applied = False
    auto_truncated = False
    if limit is None:
        sel.set("limit", exp.Limit(expression=exp.Literal.number(default)))
        effective = default
        auto_applied = True
    else:
        expr = limit.expression
        # 取字面量本身的值，不能 int(str(expr))：`LIMIT 3 -- 注释` 的注释挂在字面量上，
        # str() 会带出 `3 /* 注释 */` 导致解析失败、被静默放大成 default。
        if isinstance(expr, exp.Literal) and expr.is_int:
            n = int(expr.this)
            if n > max_rows:
                limit.set("expression", exp.Literal.number(max_rows))
                effective = max_rows
                auto_truncated = True
            else:
                effective = n
        else:
            # LIMIT 表达式非字面量（如子查询）时保守降为 default
            limit.set("expression", exp.Literal.number(default))
            effective = default
            auto_truncated = True
    return tree.sql(dialect=d), auto_applied, auto_truncated, effective


def validate_sql(
    sql: str,
    role_acl: RoleACL,
    *,
    default_limit: int = 1000,
    max_rows: int = 10000,
    dialect: str = BUSINESS_DIALECT,
    columns_by_table: dict[str, set[str]] | None = None,
    ordered_columns_by_table: dict[str, list[str]] | None = None,
) -> GuardResult:
    """SQL 安全校验主入口。

    顺序：格式 → 语句类型 → 危险函数 → 系统库 → 表ACL → 列ACL → **受限表重写** → LIMIT。

    任何越权或不合法操作抛对应 VangoghError 子类。
    返回的 GuardResult.sql 为最终可直接执行的规范化 SQL。

    ``columns_by_table``（表名 → 真实列名集合，取自 ``tables_meta.columns_json``）供
    重写层给禁列取交集用，见 :func:`_rewrite_restricted_tables`。不传时禁列不取交集
    （fail-closed），行为仍然正确，只是遇到陈旧禁列会让 SQL 炸在 Binder 上。

    ``ordered_columns_by_table``（表名 → 按定义顺序的真实列名）供非 DuckDB 方言的
    重写层把 ``SELECT *`` 展开成显式列清单——MySQL 没有 ``* EXCLUDE``。只传它时，
    ``columns_by_table`` 由它派生。

    ``dialect`` 必须与**执行端**一致（本地业务库按所选引擎、远程源按其配置）：
    解析与生成用错方言时，字符串 / 注释的词法分歧可以把一段 SQL 藏进字面量里越过表 ACL。
    """
    if ordered_columns_by_table is not None:
        # 空列清单（columns_json 登记成 []）= 未登记：丢掉，让重写层 fail-closed
        ordered_columns_by_table = {t: cs for t, cs in ordered_columns_by_table.items() if cs}
        if columns_by_table is None:
            columns_by_table = {t: set(cs) for t, cs in ordered_columns_by_table.items()}

    # 双引号检查只在正式校验、且确定落本地业务库时做：extract_table_names 会先按 MySQL
    # 宽松取表名来选源，在那里拦会把远程 DuckDB 源（双引号是标识符）一起误拦。
    tree = _parse_single_statement(
        sql, dialect, reject_double_quotes=dialect == BUSINESS_DIALECT
    )

    if isinstance(tree, FORBIDDEN_ROOT_TYPES):
        raise ForbiddenStmt(_forbidden_root_message(sql, tree))

    # 一次遍历：内部禁用节点即拒；顺带收集调用方自带的优化器提示（/*+ ... */）剥掉——
    # MAX_EXECUTION_TIME 可覆盖网关的服务端超时，SET_VAR(sql_mode=...) 可改写会话语义
    # （如关掉反斜杠转义让词法分歧复活）。
    inner_rules = dict(_FORBIDDEN_INNER_NODES)
    if dialect == BUSINESS_DIALECT:
        inner_rules.update(_MYSQL_FORBIDDEN_INNER_NODES)
    forbidden_types = tuple(inner_rules)
    hints: list[exp.Expression] = []
    for node in tree.walk():
        if isinstance(node, forbidden_types):
            raise ForbiddenStmt(
                next(r for t, r in inner_rules.items() if isinstance(node, t))
            )
        if isinstance(node, exp.Hint):
            hints.append(node)
    for hint in hints:
        hint.pop()

    # exp.Anonymous 捕获 sqlglot 不认识的自定义函数名，exp.Func 捕获已知函数
    for f in tree.find_all(exp.Anonymous):
        name = (f.name or "").upper()
        if name in FORBIDDEN_FUNCS:
            raise ForbiddenFunc(name)
    for f in tree.find_all(exp.Func):
        name = (f.sql_name() or "").upper() if hasattr(f, "sql_name") else ""
        name = name or type(f).__name__.upper()
        if name in FORBIDDEN_FUNCS:
            raise ForbiddenFunc(name)

    refs = _collect_table_refs(tree)

    # 系统库检查放在表 ACL 之前，避免 information_schema 绕过 ACL 泄露表结构
    for db, table in refs:
        if db.lower() in SYSTEM_SCHEMAS:
            raise ForbiddenStmt(f"禁止访问系统库 {db}")
    # 表 ACL 只认表名：本地业务库上 `其它库.同名表` 会读到只读账号可见的别的库。
    # 本地 SQL 一律只写表名（库由连接决定），带库名 / catalog 限定直接拒。
    if dialect == BUSINESS_DIALECT:
        for t in tree.find_all(exp.Table):
            if t.args.get("db") or t.args.get("catalog"):
                raise ForbiddenStmt(f"业务库表不允许带库名前缀：{t.sql(dialect=dialect)}，只写表名")

    # 表 ACL
    visible_tables: list[str] = []
    for _db, table in refs:
        if not role_acl.table_allowed(table):
            raise ForbiddenTable(table, role_acl.role_code, list(role_acl.allowed_tables))
        visible_tables.append(table)

    # 列 ACL（黑名单语义：默认全列可查，仅拦 "!col" 禁列；敏感值脱敏在结果集层另行处理）
    default_table = _resolve_default_table(refs)
    seen_tables = {t for _, t in refs}
    alias_to_tables = _table_aliases(tree)
    output_aliases = _collect_output_aliases(tree)
    for tbl, col in _collect_column_refs(tree):
        if col == "*":
            continue
        if not tbl and col in output_aliases:
            # 无前缀且命中输出别名：这是派生列引用（ORDER BY/GROUP BY/HAVING/
            # 外层引用），非真实表列。底层真实列已在别名定义处单独校验。
            continue
        owner = tbl or (default_table or "")
        if not owner:
            # 判不出归属（多表无前缀 / UNION）→ 放过，由 _rewrite_restricted_tables
            # 兜住，分工见其 docstring。本段不可省的价值有两条：**执行前**就拒绝，不烧一次
            # 引擎往返；以及远程源上它是唯一能给出准确错误的地方（重写层依赖的错误回译在
            # 远程路径失效）。
            continue
        # 前缀先按真实表名解，解不出再查表别名（`FROM ads_order o` 的 o）。
        # 仍解不出的是 CTE 别名或派生表输出列（`(SELECT ...) s` 的 s）——它们的列来源
        # 要做列级溯源才知道，本层不做，交给重写层。
        owners = {owner} if owner in seen_tables else alias_to_tables.get(owner, set())
        if owners and all(
            col in effective_denied_columns(role_acl, o, columns_by_table) for o in owners
        ):
            # 同名别名指向多张表时（见 _table_aliases），只有"在每张候选表上都是禁列"
            # 才敢拒——否则宁可漏判交给重写层，也不误伤合法查询。
            raise ForbiddenColumn(sorted(owners)[0], col)

    # 受限表重写：把禁列与行过滤固化进每个表引用点自己的子查询（取代旧的"row_filter
    # 注入最外层 WHERE"，那条路在 SetOperation 上无处可挂、自连接也只过滤一次）。
    _rewrite_restricted_tables(
        tree, role_acl, columns_by_table, dialect, ordered_columns_by_table
    )

    final_sql = tree.sql(dialect=_sqlglot_dialect(dialect))
    final_sql, auto_applied, auto_truncated, effective = _enforce_limit(
        final_sql, default=default_limit, max_rows=max_rows, dialect=dialect
    )
    return GuardResult(
        sql=final_sql,
        tables=visible_tables,
        auto_limit_applied=auto_applied,
        auto_limit_truncated=auto_truncated,
        effective_limit=effective,
    )
