"""SQL Guard 关键场景。"""
from __future__ import annotations

from functools import partial

import pytest
import sqlglot
from sqlglot import expressions as exp

from vangogh.common import sql_guard as _sg
from vangogh.common.errors import (
    ForbiddenColumn,
    ForbiddenFunc,
    ForbiddenStmt,
    ForbiddenTable,
    SqlParseFailed,
)
from vangogh.common.sql_guard import _normalize

# 本文件覆盖 DuckDB 方言路径（远程 DuckDB 源）；本地业务库的 MySQL 方言见
# test_sql_guard_mysql.py。
validate_sql = partial(_sg.validate_sql, dialect="duckdb")



def test_select_within_acl_ok(ops_acl):
    r = validate_sql(
        "SELECT dt, channel, amount FROM dwd_biz_revenue WHERE dt='2026-05-01'",
        ops_acl,
    )
    assert "LIMIT" in r.sql.upper()
    assert "dwd_biz_revenue" in r.tables


def test_select_injects_default_limit(ops_acl):
    r = validate_sql("SELECT dt FROM dwd_biz_revenue", ops_acl)
    assert "1000" in r.sql


def test_select_clamps_oversized_limit(ops_acl):
    r = validate_sql(
        "SELECT dt FROM dwd_biz_revenue LIMIT 99999", ops_acl, max_rows=10000
    )
    assert "10000" in r.sql


def test_reject_insert(ops_acl):
    with pytest.raises(ForbiddenStmt):
        validate_sql("INSERT INTO dwd_biz_revenue VALUES (1)", ops_acl)


def test_reject_update(ops_acl):
    with pytest.raises(ForbiddenStmt):
        validate_sql("UPDATE dwd_biz_revenue SET channel='X'", ops_acl)


def test_reject_drop(ops_acl):
    with pytest.raises(ForbiddenStmt):
        validate_sql("DROP TABLE dwd_biz_revenue", ops_acl)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT string_agg(channel, ';') AS s FROM dwd_biz_revenue",
        "SELECT channel FROM dwd_biz_revenue WHERE channel = 'a;b'",
        "SELECT channel FROM dwd_biz_revenue -- 注释里的 ; 不算\n",
        "SELECT channel FROM dwd_biz_revenue;",
        "SELECT channel FROM dwd_biz_revenue;\n-- done",
        "SELECT channel FROM dwd_biz_revenue; ;",
    ],
)
def test_semicolon_outside_statement_boundary_ok(ops_acl, sql):
    validate_sql(sql, ops_acl)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1 FROM dwd_biz_revenue; SELECT 1 FROM dwd_biz_revenue",
        "SELECT 'a;b' AS s FROM dwd_biz_revenue; DROP TABLE dwd_biz_revenue",
        "SELECT channel FROM dwd_biz_revenue;;SELECT 1",
    ],
)
def test_reject_multistatement(ops_acl, sql):
    with pytest.raises(ForbiddenStmt):
        validate_sql(sql, ops_acl)


def test_reject_unauthorized_table(ops_acl):
    with pytest.raises(ForbiddenTable):
        validate_sql("SELECT * FROM secret_users", ops_acl)


def test_reject_denied_column(ops_acl):
    # 黑名单语义：仅显式 "!secret_score" 的列被拦
    with pytest.raises(ForbiddenColumn):
        validate_sql(
            "SELECT dt, secret_score FROM dwd_biz_revenue", ops_acl
        )


def test_unlisted_column_allowed_by_default(ops_acl):
    # 策略翻转回归：未被 "!" 禁止的列（含 ACL 未枚举的列）默认放行
    r = validate_sql(
        "SELECT dt, some_unlisted_col, another_col FROM dwd_biz_revenue",
        ops_acl,
    )
    assert "dwd_biz_revenue" in r.tables


def test_denied_column_in_where_blocked(ops_acl):
    # 禁列即使只用于谓词、不出现在输出，也必须拦（防推断泄露）
    with pytest.raises(ForbiddenColumn):
        validate_sql(
            "SELECT COUNT(*) FROM dwd_biz_revenue WHERE secret_score > 0.9",
            ops_acl,
        )


def test_output_alias_in_order_by_not_forbidden(ops_acl):
    # 回归：派生列别名在 ORDER BY 中以无前缀 Column 出现，曾被误判为禁用列
    r = validate_sql(
        "SELECT channel, MAX(amount) AS max_amount FROM dwd_biz_revenue "
        "GROUP BY channel ORDER BY max_amount DESC",
        ops_acl,
    )
    assert "max_amount" in r.sql


def test_output_alias_in_group_by_and_having_not_forbidden(ops_acl):
    r = validate_sql(
        "SELECT region AS r, SUM(amount) AS total FROM dwd_biz_revenue "
        "GROUP BY r HAVING total > 0 ORDER BY r",
        ops_acl,
    )
    assert "total" in r.sql


def test_cte_output_alias_referenced_outside_not_forbidden(ops_acl):
    # CTE 内定义的别名在外层引用，同样不应触发列 ACL
    r = validate_sql(
        "WITH t AS (SELECT channel, MAX(amount) AS mx FROM dwd_biz_revenue "
        "GROUP BY channel) SELECT channel, mx FROM t ORDER BY mx DESC",
        ops_acl,
    )
    assert "mx" in r.sql


def test_alias_does_not_mask_forbidden_underlying_column(ops_acl):
    # 防过度放行：别名底层是禁用真实列时仍须拦截（real col 在 AS 左侧被收集）
    with pytest.raises(ForbiddenColumn):
        validate_sql(
            "SELECT secret_score AS s FROM dwd_biz_revenue ORDER BY s",
            ops_acl,
        )


def test_reject_information_schema(ops_acl):
    with pytest.raises(ForbiddenStmt):
        validate_sql(
            "SELECT * FROM information_schema.tables", ops_acl
        )


def test_reject_dangerous_func(ops_acl):
    with pytest.raises(ForbiddenFunc):
        validate_sql(
            "SELECT dt, SLEEP(5) FROM dwd_biz_revenue", ops_acl
        )


def test_parse_failure(ops_acl):
    with pytest.raises(SqlParseFailed):
        validate_sql("SELEC dt FROM dwd_biz_revenue WHERE", ops_acl)


def test_with_cte_allowed(ops_acl):
    r = validate_sql(
        "WITH base AS (SELECT dt, channel FROM dwd_biz_revenue) "
        "SELECT channel, SUM(amount) AS total FROM base GROUP BY channel",
        ops_acl,
    )
    assert "base" not in [t.lower() for t in r.tables]
    assert "dwd_biz_revenue" in r.tables


def test_join_within_acl(ops_acl):
    r = validate_sql(
        "SELECT r.dt, r.amount, c.cost_type "
        "FROM dwd_biz_revenue r JOIN dwd_biz_cost c ON r.dt=c.dt",
        ops_acl,
    )
    assert set(r.tables) == {"dwd_biz_revenue", "dwd_biz_cost"}


def test_join_cross_acl_denied(ops_acl):
    with pytest.raises(ForbiddenTable):
        validate_sql(
            "SELECT * FROM dwd_biz_revenue r JOIN forbidden_table f ON r.dt=f.dt",
            ops_acl,
        )


def test_row_filter_injected(sales_ops_acl):
    r = validate_sql("SELECT * FROM dwd_sales_order", sales_ops_acl)
    assert "dept_id" in r.sql


# 历史回归点：sqlglot 把 `WITH cte AS (...) SELECT ... UNION ALL SELECT ...` 解析成
# exp.Union 作根，老白名单一刀切掉了 ecom-ba-analyst 的全部模板。下面整组用例
# 围绕 SetOperation / 黑名单边界 / 正常查询放行 防回归。


@pytest.mark.parametrize(
    "op", ["UNION ALL", "INTERSECT", "EXCEPT"]
)
def test_set_operation_passes_validation(ops_acl, op):
    r = validate_sql(
        f"SELECT dt FROM dwd_biz_revenue {op} SELECT dt FROM dwd_biz_cost",
        ops_acl,
    )
    assert set(r.tables) == {"dwd_biz_revenue", "dwd_biz_cost"}


def test_with_union_template_shape_passes(ops_acl):
    # 对齐生产模板 shape：CTE + UNION ALL（FULL OUTER JOIN 模拟）
    r = validate_sql(
        "WITH a AS (SELECT dt FROM dwd_biz_revenue) "
        "SELECT dt FROM a UNION ALL SELECT dt FROM dwd_biz_cost",
        ops_acl,
    )
    assert set(r.tables) == {"dwd_biz_revenue", "dwd_biz_cost"}


def test_union_injects_default_limit(ops_acl):
    r = validate_sql(
        "SELECT dt FROM dwd_biz_revenue UNION ALL SELECT dt FROM dwd_biz_cost",
        ops_acl,
    )
    assert r.auto_limit_applied is True
    assert r.effective_limit == 1000
    assert r.sql.rstrip().upper().endswith("LIMIT 1000")


def test_union_clamps_oversized_limit(ops_acl):
    r = validate_sql(
        "SELECT dt FROM dwd_biz_revenue UNION ALL SELECT dt FROM dwd_biz_cost "
        "LIMIT 99999",
        ops_acl,
        max_rows=10000,
    )
    assert r.auto_limit_truncated is True
    assert r.effective_limit == 10000
    assert "10000" in r.sql


def test_union_blocks_cross_acl_table(ops_acl):
    # 防止"只校验左臂"的回归
    with pytest.raises(ForbiddenTable):
        validate_sql(
            "SELECT dt FROM dwd_biz_revenue UNION ALL SELECT dt FROM secret_users",
            ops_acl,
        )


def test_union_blocks_cross_acl_column(ops_acl):
    with pytest.raises(ForbiddenColumn):
        validate_sql(
            "SELECT dt FROM dwd_biz_revenue "
            "UNION ALL "
            "SELECT secret_score FROM dwd_biz_revenue",
            ops_acl,
        )


def test_set_operation_with_row_filter_now_supported(sales_ops_acl):
    """row_filter 角色可以用 UNION 了——受限表重写解掉了这条历史限制。

    旧实现把 row_filter 挂在最外层 WHERE 上，SetOperation 没有单一外层 WHERE 可挂，
    只能整条拒绝。重写按**表引用点**加过滤，两个分支各自带上 dept_id，不再需要拒绝。
    """
    r = validate_sql(
        "SELECT * FROM dwd_sales_order UNION ALL SELECT * FROM dwd_sales_order",
        sales_ops_acl,
    )
    # 两个分支各自被重写，各带一份行过滤
    assert r.sql.count("dept_id = 1") == 2


# 黑名单根类型：read-only 拦得住 DML/DDL，但 ATTACH / COPY TO / INSTALL / SHOW
# 等"不写本库但仍危险"的副作用语句要靠这层。
_DANGEROUS_ROOT_SQLS = [
    "ATTACH 'http://evil/x.db'",
    "DETACH x",
    "COPY (SELECT 1) TO '/tmp/leak.csv'",
    "COPY dwd_biz_revenue FROM '/etc/passwd'",
    "INSTALL httpfs",
    "SET memory_limit='10GB'",
    "PRAGMA enable_external_access=true",
    "USE db.schema",
    "COMMENT ON TABLE dwd_biz_revenue IS 'x'",
    "BEGIN TRANSACTION",
    "COMMIT",
    "ROLLBACK",
    "TRUNCATE TABLE dwd_biz_revenue",
    "MERGE INTO dwd_biz_revenue USING dwd_biz_cost ON dwd_biz_revenue.dt=dwd_biz_cost.dt "
    "WHEN MATCHED THEN DELETE",
    "SHOW TABLES",
    "DESCRIBE dwd_biz_revenue",
    # sqlglot 兜底 Command：LOAD / VACUUM / EXPLAIN / RESET 都落这里
    "LOAD httpfs",
    "VACUUM",
    "EXPLAIN SELECT dt FROM dwd_biz_revenue",
    "RESET memory_limit",
]


@pytest.mark.parametrize("sql", _DANGEROUS_ROOT_SQLS)
def test_dangerous_root_types_refused(ops_acl, sql):
    with pytest.raises(ForbiddenStmt):
        validate_sql(sql, ops_acl)


@pytest.mark.parametrize(
    "sql",
    [
        # 嵌在 Select 里的危险函数：根黑名单拦不到，靠 FORBIDDEN_FUNCS
        "SELECT * FROM read_csv('http://attacker/leak.csv')",
        "SELECT * FROM read_parquet('s3://bucket/x.parquet')",
        "SELECT * FROM glob('/etc/*')",
        # 同能力别名/变体：漏掉任何一个都等于没拦
        "SELECT * FROM parquet_scan('s3://bucket/x.parquet')",
        "SELECT * FROM read_ndjson('http://attacker/leak.ndjson')",
        "SELECT * FROM read_ndjson_auto('/etc/passwd')",
        "SELECT * FROM read_ndjson_objects('/tmp/x.ndjson')",
        "SELECT * FROM read_xlsx('/tmp/secret.xlsx')",
        "SELECT * FROM sniff_csv('/etc/passwd')",
    ],
)
def test_dangerous_funcs_refused(ops_acl, sql):
    with pytest.raises(ForbiddenFunc):
        validate_sql(sql, ops_acl)


# 正常查询：老白名单误挡过的 shape 必须放行


def test_values_allowed(ops_acl):
    r = validate_sql("VALUES (1), (2), (3)", ops_acl)
    assert r.tables == []


def test_from_first_syntax_allowed(ops_acl):
    r = validate_sql("FROM dwd_biz_revenue SELECT dt, amount", ops_acl)
    assert "dwd_biz_revenue" in r.tables


def test_qualify_clause_allowed(ops_acl):
    r = validate_sql(
        "SELECT dt, amount FROM dwd_biz_revenue "
        "QUALIFY ROW_NUMBER() OVER (PARTITION BY dt ORDER BY amount) = 1",
        ops_acl,
    )
    assert "dwd_biz_revenue" in r.tables


def test_recursive_cte_allowed(ops_acl):
    r = validate_sql(
        "WITH RECURSIVE seq AS ("
        "  SELECT 1 AS n UNION ALL SELECT n+1 FROM seq WHERE n<5"
        ") SELECT n FROM seq",
        ops_acl,
    )
    assert r.tables == []


# ---------------------------------------------------------------------------
# 曾经兜不住的三种形态：现在由受限表重写接住
# ---------------------------------------------------------------------------
#
# 这三条历史上刻意断言"放行"，是列 ACL `if not owner: continue`（多表且列无前缀时
# 判不出归属）那个缺口的可执行文档。受限表重写落地后它们全部翻正：禁列被 EXCLUDE
# 出子查询的输出，引用它的 SQL 在 DuckDB 的 Binder 阶段就失败。
#
# 这里只断言**重写产物的结构**（禁列不在任何输出作用域里）；重写后 SQL 在真实
# DuckDB 上确实报错的端到端证明在 tests/unit/test_sql_rewrite.py。
#
# 注意断言口径：`secret_score` 仍会出现在 SQL 文本里（它既是 SELECT 的引用，也是
# EXCLUDE 的参数），所以不能用 "not in r.sql" 这种字符串判断——要看它是否被排除。


def _excluded_cols(sql: str) -> set[str]:
    """从重写产物里取出所有被 EXCLUDE 掉的列名。

    用 sqlglot 解析而不是正则扫文本：EXCLUDE 的渲染形式（空格、引号、换行）由 sqlglot
    决定，正则一旦对不上会返回空集，让这几条断言以"安全回归"的样子失败。
    """
    tree = sqlglot.parse_one(sql, dialect="duckdb")
    return {
        _normalize(col.name)
        for star in tree.find_all(exp.Star)
        for col in (star.args.get("except_") or [])
    }


def test_subquery_injection_now_blocked_by_rewrite(ops_acl):
    """标量子查询曾能把禁列带出来；现在该表的引用点已被裁列。"""
    r = validate_sql(
        "SELECT (SELECT MAX(secret_score) FROM dwd_biz_revenue) AS leak, 1 AS x "
        "FROM dwd_biz_cost",
        ops_acl,
    )
    assert "secret_score" in _excluded_cols(r.sql)


def test_join_injection_now_blocked_by_rewrite(ops_acl):
    """JOIN 后列名无前缀 → 检查层判不出归属 → 由重写层接住。"""
    r = validate_sql(
        "SELECT secret_score FROM dwd_biz_cost JOIN dwd_biz_revenue ON 1=1",
        ops_acl,
    )
    assert sorted(r.tables) == ["dwd_biz_cost", "dwd_biz_revenue"]
    assert "secret_score" in _excluded_cols(r.sql)


def test_union_injection_now_blocked_by_rewrite(ops_acl):
    """UNION 分支同样逐个被重写。"""
    r = validate_sql(
        "SELECT dt FROM dwd_biz_cost UNION ALL SELECT secret_score FROM dwd_biz_revenue",
        ops_acl,
    )
    assert sorted(r.tables) == ["dwd_biz_cost", "dwd_biz_revenue"]
    assert "secret_score" in _excluded_cols(r.sql)


def test_direct_denied_column_is_still_blocked(ops_acl):
    """对照组：不绕弯子直接引用禁列时，闸门确实会拦——证明上面三条不是配置错了。"""
    with pytest.raises(ForbiddenColumn):
        validate_sql("SELECT secret_score FROM dwd_biz_revenue", ops_acl)
