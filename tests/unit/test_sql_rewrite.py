"""受限表重写：禁列 / 行过滤在真实 DuckDB 上的端到端行为。

与 test_sql_guard.py 的分工：那边断言重写产物的**结构**，这边把重写后的 SQL 真的
喂给 DuckDB 执行，证明禁列确实取不到、正常查询确实不受影响。

为什么必须在真实引擎上验：重写层的防护不是我们自己实现的判断，而是把
"这列根本不在作用域里"这件事交给 DuckDB 的 Binder。只比对字符串的测试无法证明
引擎真的会拒绝——EXCLUDE 的三条边界（列不存在、排空、空括号）也全是引擎行为。
"""
from __future__ import annotations

from functools import partial

import duckdb
import pytest

from vangogh.common import sql_guard as _sg
from vangogh.common.errors import (
    BackendColumnMissing,
    ForbiddenColumn,
    ForbiddenTable,
    SqlParseFailed,
)
from vangogh.common.sql_guard import RoleACL
from vangogh.gateway.query_service import _reclassify_denied_column

# 本文件覆盖 DuckDB 方言路径（远程 DuckDB 源）；本地业务库的 MySQL 方言见
# test_sql_guard_mysql.py。
validate_sql = partial(_sg.validate_sql, dialect="duckdb")
extract_table_names = partial(_sg.extract_table_names, dialect="duckdb")


# 与 tables_meta.columns_json 同构：表名 → 真实列名集合
COLUMNS = {
    "ads_order": {"id", "dt", "gmv", "real_pay", "channel"},
    "ads_q": {"id", "ans"},
}


@pytest.fixture
def conn():
    c = duckdb.connect()
    c.execute("CREATE TABLE ads_order(id INT, dt INT, gmv INT, real_pay INT, channel VARCHAR)")
    c.execute("CREATE TABLE ads_q(id INT, ans VARCHAR)")
    c.execute("INSERT INTO ads_order VALUES (1, 20260914, 100, 50, 'wx')")
    c.execute("INSERT INTO ads_q VALUES (1, 'A')")
    yield c
    c.close()


@pytest.fixture
def ur_acl() -> RoleACL:
    """用研角色：订单表禁金额类列，问卷表无限制。"""
    return RoleACL(
        role_code="ecom-ur-analyst",
        allowed_tables={"ads_order": ["!gmv", "!real_pay"], "ads_q": []},
        row_filters={},
    )


def _run(conn, sql: str, acl: RoleACL):
    return conn.execute(validate_sql(sql, acl, columns_by_table=COLUMNS).sql).fetchall()


# --------------------------------------------------------------------------
# 四种曾经绕得过去的形态，现在全部被引擎拒绝
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        pytest.param(
            "SELECT gmv FROM ads_order JOIN ads_q ON 1=1",
            id="join-无前缀",  # 检查层判不出归属，历史缺口
        ),
        pytest.param(
            "SELECT (SELECT MAX(gmv) FROM ads_order) AS leak FROM ads_q",
            id="标量子查询",
        ),
        pytest.param(
            "SELECT ans FROM ads_q UNION ALL SELECT gmv FROM ads_order",
            id="union分支",
        ),
        pytest.param(
            "WITH c AS (SELECT gmv FROM ads_order JOIN ads_q ON 1=1) SELECT * FROM c",
            id="cte内多表",
        ),
        pytest.param(
            "SELECT s.gmv FROM (SELECT * FROM ads_order) s",
            id="派生表输出列",  # s.gmv 要做列级溯源才知道来自 ads_order，检查层不做
        ),
    ],
)
def test_denied_column_unreachable_in_every_shape(conn, ur_acl, sql):
    with pytest.raises(duckdb.BinderException, match="gmv"):
        _run(conn, sql, ur_acl)


@pytest.mark.parametrize(
    "sql",
    [
        pytest.param("SELECT gmv FROM ads_order", id="单表无前缀"),
        pytest.param("SELECT ads_order.gmv FROM ads_order", id="表名做前缀"),
        pytest.param(
            "WITH c AS (SELECT gmv FROM ads_order) SELECT * FROM c", id="cte内单表"
        ),
        pytest.param(
            "SELECT o.gmv FROM ads_order o JOIN ads_q q ON o.id = q.id",
            id="表别名前缀",  # LLM 最常见的写法
        ),
        pytest.param(
            "SELECT (SELECT SUM(x.gmv) FROM ads_order x WHERE x.id = q.id) AS leak FROM ads_q q",
            id="标量子查询内的别名前缀",
        ),
    ],
)
def test_check_layer_gives_precise_error_when_owner_resolvable(ur_acl, sql):
    """能判出列归属时由检查层抛 FORBIDDEN_COLUMN，不必等引擎报错。

    两层的边界：检查层认得出"无前缀单表"、"表名做前缀"与**表别名**（`_table_aliases`
    静态解 `FROM ads_order o` 的 o → ads_order），认不出的是多表无前缀、UNION，
    以及派生表输出列——那些落到重写层，由引擎拒绝。

    别名这条尤其要紧：它是 LLM 写 SQL 最常见的形式，靠引擎兜底时错误信息还得反向
    翻译（`标量子查询内的别名前缀` 那条在 DuckDB 上报的是 `Referenced table "x" not
    found`，与列名毫无关系，翻不回来），远程数据源上更是彻底失效。
    """
    with pytest.raises(ForbiddenColumn):
        validate_sql(sql, ur_acl, columns_by_table=COLUMNS)


def test_same_alias_for_two_tables_is_not_over_rejected(conn, ur_acl):
    """同名别名指向两张表、列只在其中一张上是禁列 → 检查层不敢拒，交给重写层。

    `_table_aliases` 不做作用域解析，这里 x 既是 ads_order 又是 ads_q。宁可漏判
    （重写层照样拦得住越权的那半边），也不能误伤合法查询。
    """
    sql = "SELECT (SELECT COUNT(x.ans) FROM ads_q x) AS a FROM ads_order x"
    assert _run(conn, sql, ur_acl) == [(1,)]


# --------------------------------------------------------------------------
# 正常查询不受影响
# --------------------------------------------------------------------------


def test_allowed_columns_still_queryable(conn, ur_acl):
    assert _run(conn, "SELECT id, dt, channel FROM ads_order", ur_acl) == [
        (1, 20260914, "wx")
    ]


def test_join_analysis_unaffected(conn, ur_acl):
    """问卷 × 订单关联分析——这是 ecom-ur-analyst 的核心场景，必须照常可用。"""
    rows = _run(
        conn,
        "SELECT q.ans, o.channel FROM ads_q q JOIN ads_order o ON o.id = q.id",
        ur_acl,
    )
    assert rows == [("A", "wx")]


def test_select_star_returns_narrowed_columns(conn, ur_acl):
    """SELECT * 拿到的是裁过的列集，与 describe_table 展示的一致。"""
    cur = conn.execute(validate_sql("SELECT * FROM ads_order", ur_acl, columns_by_table=COLUMNS).sql)
    assert {d[0] for d in cur.description} == {"id", "dt", "channel"}


def test_no_restriction_leaves_sql_byte_identical():
    """无禁列无行过滤的角色：重写必须是零开销的 no-op（不包子查询）。"""
    acl = RoleACL(role_code="free", allowed_tables={"ads_order": []}, row_filters={})
    out = validate_sql("SELECT id FROM ads_order", acl, columns_by_table=COLUMNS).sql
    assert out == "SELECT id FROM ads_order LIMIT 1000"


# --------------------------------------------------------------------------
# EXCLUDE 的边界（全是引擎行为，改动前务必重跑）
# --------------------------------------------------------------------------


def test_stale_denied_column_degrades_to_noop(conn):
    """禁列指向已下线的列时取交集退化为 no-op，而不是炸掉该角色的所有查询。

    数仓改个列名就让一个角色完全不能取数，是比"少禁一列"严重得多的故障。
    代价是这条保护静默失效——由 audit 的 stale_denies 扫描负责发现。
    """
    acl = RoleACL(
        role_code="stale", allowed_tables={"ads_order": ["!已下线列"]}, row_filters={}
    )
    assert _run(conn, "SELECT id FROM ads_order", acl) == [(1,)]


def test_denied_columns_are_quoted(conn):
    """中文 / 含空格的列名必须带引号进 EXCLUDE，否则重写产物语法错误。"""
    conn.execute('CREATE TABLE t_cn(id INT, "渠道组" VARCHAR)')
    conn.execute("INSERT INTO t_cn VALUES (1, 'x')")
    acl = RoleACL(role_code="cn", allowed_tables={"t_cn": ["!渠道组"]}, row_filters={})
    sql = validate_sql("SELECT * FROM t_cn", acl, columns_by_table={"t_cn": {"id", "渠道组"}}).sql
    assert '"渠道组"' in sql
    assert conn.execute(sql).fetchall() == [(1,)]


# --------------------------------------------------------------------------
# 行过滤：按引用点注入，UNION 不再被拒
# --------------------------------------------------------------------------


def test_row_filter_applied_per_reference(conn):
    acl = RoleACL(
        role_code="rf",
        allowed_tables={"ads_order": []},
        row_filters={"ads_order": "channel = 'none'"},
    )
    assert _run(conn, "SELECT id FROM ads_order", acl) == []


def test_row_filter_survives_union(conn):
    """旧实现遇 SetOperation 直接整条拒绝；重写按分支各挂一份过滤。"""
    acl = RoleACL(
        role_code="rf",
        allowed_tables={"ads_order": []},
        row_filters={"ads_order": "channel = 'none'"},
    )
    assert _run(conn, "SELECT id FROM ads_order UNION ALL SELECT id FROM ads_order", acl) == []


def test_self_join_rewrites_both_references(conn):
    acl = RoleACL(
        role_code="rf",
        allowed_tables={"ads_order": ["!gmv"]},
        row_filters={"ads_order": "dt > 0"},
    )
    sql = validate_sql(
        "SELECT a.id FROM ads_order a JOIN ads_order b ON a.id = b.id",
        acl,
        columns_by_table=COLUMNS,
    ).sql
    assert sql.count("EXCLUDE") == 2
    assert sql.count("dt > 0") == 2
    assert conn.execute(sql).fetchall() == [(1,)]


# --------------------------------------------------------------------------
# extract_table_names：网关靠它在校验前拿到表名去查元数据
# --------------------------------------------------------------------------


def test_extract_table_names_skips_cte_aliases():
    names = extract_table_names(
        "WITH c AS (SELECT * FROM ads_order) SELECT * FROM c JOIN ads_q ON 1=1"
    )
    assert sorted(names) == ["ads_order", "ads_q"]


def test_extract_table_names_rejects_unparseable():
    with pytest.raises(SqlParseFailed):
        extract_table_names("SELECT FROM WHERE ((((")


# --------------------------------------------------------------------------
# 错误回译：被重写拦下的禁列要以权限语义返回，而不是"列不存在"
# --------------------------------------------------------------------------


def test_binder_error_on_denied_column_translated_to_forbidden(ur_acl):
    """重写拦下的禁列会以 BACKEND_COLUMN_MISSING 冒出来，必须翻回 FORBIDDEN_COLUMN。

    不翻的话 agent 看到"列 gmv 不存在"会以为自己写错了列名，换着花样重试同一个
    被禁字段——既烧配额又永远试不出来。
    """
    out = _reclassify_denied_column(BackendColumnMissing("gmv"), ur_acl)
    assert out.code == "FORBIDDEN_COLUMN"
    assert out.details["table"] == "ads_order"
    assert out.details["column"] == "gmv"


def test_genuinely_missing_column_keeps_its_own_error(ur_acl):
    """真的列不存在（不在禁列里）时不能伪装成权限问题——那会掩盖 schema 漂移。"""
    out = _reclassify_denied_column(BackendColumnMissing("typo_col"), ur_acl)
    assert out.code == "BACKEND_COLUMN_MISSING"


def test_unrelated_errors_pass_through(ur_acl):
    err = ForbiddenTable("secret", "ur")
    assert _reclassify_denied_column(err, ur_acl) is err
