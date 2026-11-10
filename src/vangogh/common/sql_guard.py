"""SQL AST 白名单校验 + 受限表重写。PRD §7。

只接受 SELECT / WITH...SELECT；逐条收集表/列引用并交给 RoleACL 校验；
强制注入 LIMIT；禁用危险函数与系统库。

列/行级数据范围由检查层（``validate_sql`` 的列 ACL 段）与重写层
（:func:`_rewrite_restricted_tables`）两层共同保证，分工与取舍见后者的 docstring。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

import sqlglot
from sqlglot import expressions as exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.tokens import TokenType

from vangogh.common.errors import (
    ForbiddenColumn,
    ForbiddenFunc,
    ForbiddenStmt,
    ForbiddenTable,
    SqlParseFailed,
)

# 策略：黑名单根类型 + 黑名单函数；其余 read-only 查询形状一律放行，避免每出
# 一种新 query 节点（PIVOT/QUALIFY/FROM-first/RECURSIVE…）都回头打补丁。
# read-only DuckDB 是第二道防线，但 ATTACH / COPY TO / INSTALL / PRAGMA 等副作用
# 命令并不写本库，read-only 拦不住，必须靠本黑名单。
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
}

SYSTEM_SCHEMAS = {
    # DuckDB 内置 schema；用户库默认 schema 是 main，不在禁列
    "information_schema",
    "pg_catalog",
    "system",
    "temp",
}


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
    # 不支持按调用者取值的占位符，见 PRD §7.4）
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


def _parse_single_statement(sql: str, dialect: str) -> exp.Expression:
    """解析出**恰好一条** SELECT 语句，否则抛对应的 VangoghError。

    `validate_sql` 与 `extract_table_names` 共用这道前置闸门。分号检查刻意早于 parse：
    sqlglot 对 "SELECT 1; DROP TABLE x" 可能只返回第一条，这是防御纵深的第一道闸。
    分号按词法 token 判断而非裸子串：字符串字面量 / 引号标识符 / 注释里的 ';'
    （如 ``string_agg(col, ';')``）不是语句分隔符，不应误拦。
    两个入口共用一份实现，才不会出现"一个入口认为是单语句、另一个不认"的分歧。
    """
    try:
        d = Dialect.get_or_raise(dialect)
    except ValueError as e:
        raise SqlParseFailed(str(e)) from e
    try:
        # 只分一次词：分号检查与 parser 用同一份 token 流
        tokens = d.tokenize(sql)
    except sqlglot.errors.TokenError as e:
        raise SqlParseFailed(str(e)) from e
    # 末尾分号（含 "; ;"、"; -- 注释"，注释不产生 token）是语句结束符，不算第二条
    while tokens and tokens[-1].token_type == TokenType.SEMICOLON:
        tokens.pop()
    if not tokens:
        raise SqlParseFailed("empty sql")
    if any(t.token_type == TokenType.SEMICOLON for t in tokens):
        raise ForbiddenStmt("禁止多语句")
    try:
        parsed = d.parser().parse(tokens, sql)
    except sqlglot.errors.ParseError as e:
        raise SqlParseFailed(str(e)) from e
    stmts = [p for p in parsed if p is not None]
    if len(stmts) != 1:  # 分号已在上面拦过，这里只是防御纵深
        raise ForbiddenStmt("禁止多语句")
    return cast(exp.Expression, stmts[0])


def extract_table_names(sql: str, dialect: str = "duckdb") -> list[str]:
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

    与真实列取交集，是因为 ``EXCLUDE`` 一个不存在的列会让 DuckDB 报 BinderException，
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
    return denied if real_cols is None else denied & real_cols


def _rewrite_restricted_tables(
    tree: exp.Expression,
    role_acl: RoleACL,
    columns_by_table: dict[str, set[str]] | None,
    dialect: str,
) -> None:
    """把受限表的**每个引用点**就地替换成已裁列 + 已过滤的内联子查询。

    ``FROM t`` → ``FROM (SELECT * EXCLUDE (禁列...) FROM t WHERE 行过滤) AS t``

    ## 为什么要有这一层（而不是只靠列 ACL 检查）

    检查层（本文件的列 ACL 段）能解真实表名与表别名，但"多表 JOIN 且列无前缀"、
    派生表输出列（``(SELECT ...) s`` 的 ``s.col``）这些形态仍判不出归属，只能跳过——
    那是一个可绕过点，UNION 形态同样穿得过去。重写层不做归属推断：
    被禁的列在子查询的输出里**根本不存在**，怎么 JOIN、怎么嵌套、怎么 UNION 都拿不到，
    由 DuckDB 的 Binder 直接拒绝。

    两层刻意并存、各司其职：**检查层管报错友好**（显式引用禁列时抛 FORBIDDEN_COLUMN，
    agent 一看就知道别再试了），**重写层管真的拦住**（兜住检查层判不出的那些形态，
    代价是错误信息退化成 Binder Error，由 business_db 的错误映射补回来）。

    ## 三条边界都是实测出来的，勿凭直觉简化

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
    依赖 DuckDB 的英文文案，远程源上直接失效。别名形态已由检查层的 :func:`_table_aliases`
    静态接管，剩下的是**派生表输出列**（``(SELECT ...) s`` 的 ``s.col``）——要静态判定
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

        star = exp.Star(except_=[exp.column(c) for c in sorted(denied)]) if denied else exp.Star()
        inner = exp.Select().select(star).from_(source)
        if row_filter:
            inner = inner.where(sqlglot.parse_one(row_filter, dialect=dialect))

        tb.replace(
            exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier(alias)))
        )


def _enforce_limit(
    sql: str, default: int, max_rows: int, dialect: str = "duckdb"
) -> tuple[str, bool, bool, int]:
    """对最外层 SELECT 注入或截断 LIMIT，防止全表扫描打穿业务库。

    返回 (final_sql, auto_applied, auto_truncated, effective_limit)：
      - auto_applied=True：原 SQL 没有 LIMIT，由网关注入
      - auto_truncated=True：原 SQL 自带 LIMIT 但超过 max_rows，被向下截断
      - effective_limit：最终下发到引擎的 LIMIT 值（0 表示未能解析，例如非 SELECT 顶层）

    仅修改最外层——子查询/CTE 内部 LIMIT 由业务自决，不干预。
    """
    tree = sqlglot.parse_one(sql, dialect=dialect)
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
        try:
            n = int(str(limit.expression))
            if n > max_rows:
                limit.set("expression", exp.Literal.number(max_rows))
                effective = max_rows
                auto_truncated = True
            else:
                effective = n
        except Exception:  # noqa: BLE001
            # LIMIT 表达式非字面量（如子查询）时保守降为 default
            limit.set("expression", exp.Literal.number(default))
            effective = default
            auto_truncated = True
    return tree.sql(dialect=dialect), auto_applied, auto_truncated, effective


def validate_sql(
    sql: str,
    role_acl: RoleACL,
    *,
    default_limit: int = 1000,
    max_rows: int = 10000,
    dialect: str = "duckdb",
    columns_by_table: dict[str, set[str]] | None = None,
) -> GuardResult:
    """SQL 安全校验主入口。

    顺序：格式 → 语句类型 → 危险函数 → 系统库 → 表ACL → 列ACL → **受限表重写** → LIMIT。

    任何越权或不合法操作抛对应 VangoghError 子类。
    返回的 GuardResult.sql 为最终可直接执行的规范化 SQL。

    ``columns_by_table``（表名 → 真实列名集合，取自 ``tables_meta.columns_json``）供
    重写层给禁列取交集用，见 :func:`_rewrite_restricted_tables`。不传时禁列不取交集
    （fail-closed），行为仍然正确，只是遇到陈旧禁列会让 SQL 炸在 Binder 上。
    """
    tree = _parse_single_statement(sql, dialect)

    if isinstance(tree, FORBIDDEN_ROOT_TYPES):
        raise ForbiddenStmt(f"禁止 {type(tree).__name__}")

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

    # 表 ACL
    visible_tables: list[str] = []
    for _db, table in refs:
        if not role_acl.table_allowed(table):
            raise ForbiddenTable(table, role_acl.role_code)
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
    _rewrite_restricted_tables(tree, role_acl, columns_by_table, dialect)

    final_sql = tree.sql(dialect=dialect)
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
