"""本地业务库方言下的 SQL 守卫与模板渲染。

DuckDB 方言（远程 DuckDB 源）的同类用例在 test_sql_guard.py / test_sql_rewrite.py。
本文件守护切到 MySQL 方言后新增的边界：

* 解析方言必须与执行端一致——反斜杠转义的字面量里藏一个 UNION 不能越过表 ACL；
* MySQL 特有的副作用 / 侧信道（KILL、锁定读、SELECT INTO、会话 / 用户变量、优化器提示）；
* 禁列没有 ``* EXCLUDE``，改为显式列清单——在真实引擎（SQLite 执行 MySQL 方言输出）
  上验证每种形态都拿不到禁列；
* 模板字符串参数里的反斜杠一律拒绝（两种方言对它的语义相反）。
"""
from __future__ import annotations

import sqlite3

import pytest

from vangogh.common.errors import (
    ForbiddenColumn,
    ForbiddenFunc,
    ForbiddenStmt,
    ForbiddenTable,
    RoleConfigIncomplete,
    TemplateParamInvalid,
    VangoghError,
)
from vangogh.common.sql_guard import RoleACL, validate_sql
from vangogh.common.template_render import RenderPolicy, render_sql

_ACL = RoleACL(role_code="r", allowed_tables={"t": ["*"], "ads_order": ["!gmv", "!real_pay"]})

ORDERED = {"ads_order": ["id", "dt", "gmv", "real_pay", "channel"], "t": ["a", "b"]}
COLUMNS = {k: set(v) for k, v in ORDERED.items()}


def _v(sql: str, acl: RoleACL = _ACL):
    return validate_sql(sql, acl, columns_by_table=COLUMNS, ordered_columns_by_table=ORDERED)


# ---------------- 方言一致性 ----------------


def test_backslash_escaped_literal_cannot_hide_union():
    """MySQL 默认 sql_mode 下 ``'a\\''`` 是一个完整字面量，后面的 UNION 是真实子句。

    按 DuckDB 方言解析会把整段吞进字面量、只看到表 t——执行端却会跑 UNION。
    """
    sql = "SELECT 'a\\'' UNION SELECT phone FROM secret -- ' AS x FROM t"
    with pytest.raises(ForbiddenTable):
        _v(sql)


def test_backtick_identifiers_and_regexp_pass():
    r = _v("SELECT a AS `别名`, `a` FROM `t` WHERE b REGEXP 'x'")
    assert "`别名`" in r.sql
    assert "REGEXP_LIKE(b, 'x')" in r.sql  # 实测可执行


@pytest.mark.parametrize(
    "sql",
    [
        # DuckDB 习惯的列名写法：MySQL 下是常量，GROUP BY 常量 → 整表一行，静默算错
        'SELECT "a", count(*) FROM t GROUP BY "a"',
        "SELECT a FROM t WHERE b = \"x\"",
        'SELECT a "别名" FROM t',  # 省略 AS 的别名也拒（无法和相邻字面量区分）
        'SELECT a AS `x` FROM t ORDER BY "x"',  # ORDER BY 常量 = 不排序
    ],
)
def test_double_quoted_literals_refused(sql):
    with pytest.raises(ForbiddenStmt, match="双引号"):
        _v(sql)


def test_extract_table_names_does_not_refuse_double_quotes():
    """选源前的宽松取表名不做双引号检查（远程 DuckDB 源要靠它选源）。"""
    from vangogh.common.sql_guard import extract_table_names

    assert extract_table_names('SELECT "a" FROM t') == ["t"]


@pytest.mark.parametrize("dialect", ["mysql", "duckdb"])
@pytest.mark.parametrize(
    "sql",
    ["SELECT a FROM t LIMIT 3 -- c", "SELECT a FROM t LIMIT 3 /* c */", "SELECT a FROM t LIMIT 3"],
)
def test_explicit_limit_with_trailing_comment_kept(sql, dialect):
    """回归：注释挂在 LIMIT 字面量上时曾解析失败，被静默放大成 default_limit。"""
    r = validate_sql(sql, _ACL, default_limit=100000, max_rows=100000, dialect=dialect)
    assert r.effective_limit == 3
    assert not r.auto_limit_truncated
    assert "LIMIT 3" in r.sql


@pytest.mark.parametrize(
    "sql, expected",
    [
        # sqlglot 原生会生成 CAST(a / 2 AS SIGNED)，MySQL 四舍五入：5 DIV 2 得 3
        ("SELECT a DIV 2 FROM t", "a DIV 2"),
        ("SELECT -5 DIV 2 FROM t", "-5 DIV 2"),
        # 原生把 VAR_SAMP 生成成 VARIANCE（MySQL 里是总体方差），VAR_POP 生成成不存在的函数
        ("SELECT VAR_SAMP(a) FROM t", "VAR_SAMP(a)"),
        ("SELECT VAR_POP(a) FROM t", "VAR_POP(a)"),
        # MySQL 的 VARIANCE 本就是总体方差，不能被改成样本方差
        ("SELECT VARIANCE(a) FROM t", "VAR_POP(a)"),
        ("SELECT STDDEV_SAMP(a), STDDEV_POP(a), STDDEV(a) FROM t", "STDDEV_SAMP(a), STDDEV_POP(a), STDDEV(a)"),
    ],
)
def test_mysql_round_trip_keeps_semantics(sql, expected):
    """守卫解析后再生成的 SQL 就是引擎执行的 SQL，往返不能改变语义（实测过偏差）。"""
    assert expected in _v(sql).sql


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a, b, COUNT(*) FROM t GROUP BY a, b WITH ROLLUP LIMIT 40",
        "SELECT a, COUNT(*) FROM t GROUP BY a WITH ROLLUP HAVING COUNT(*) > 1 LIMIT 3",
        "SELECT a, COUNT(*) FROM t GROUP BY a WITH ROLLUP ORDER BY a LIMIT 3",
    ],
)
def test_with_rollup_followed_by_limit_parses(sql):
    """回归：``WITH ROLLUP LIMIT n`` 曾把 LIMIT 当成分组列而解析失败。"""
    r = _v(sql)
    assert "WITH ROLLUP" in r.sql
    assert r.effective_limit in (3, 40)


def test_double_quoted_alias_after_as_allowed():
    """``AS "别名"`` 在 MySQL 下就是别名，语义正确，放行。"""
    r = _v('SELECT a AS "别名" FROM t')
    assert "`别名`" in r.sql


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 'say \"hi\"' AS `x` FROM t",  # 单引号字面量里的双引号
        "SELECT a FROM t -- \"c\"",  # 注释里的双引号
        "SELECT a FROM t /* \"c\" */",
    ],
)
def test_double_quote_inside_literal_or_comment_allowed(sql):
    _v(sql)


def test_double_quotes_still_identifiers_for_duckdb_sources():
    """远程 DuckDB 源的双引号是标识符，不受此限。"""
    r = validate_sql('SELECT "a" FROM t', _ACL, dialect="duckdb")
    assert '"a"' in r.sql


def test_mysql_limit_offset_form_is_clamped():
    r = validate_sql("SELECT a FROM t LIMIT 5, 999999", _ACL, max_rows=100)
    assert r.auto_limit_truncated is True and r.effective_limit == 100


# ---------------- MySQL 特有的副作用 / 侧信道 ----------------


@pytest.mark.parametrize(
    ("sql", "exc"),
    [
        ("KILL 1", ForbiddenStmt),
        ("KILL QUERY 1", ForbiddenStmt),
        ("SELECT a FROM t FOR UPDATE", ForbiddenStmt),
        ("SELECT a INTO @v FROM t", ForbiddenStmt),  # sqlglot 会改写成 CREATE TABLE AS
        ("SELECT @@sql_mode FROM t", ForbiddenStmt),
        ("SELECT @x := 1 FROM t", ForbiddenStmt),
        ("SELECT @x FROM t", ForbiddenStmt),
        ("SELECT * FROM mysql.user", ForbiddenStmt),
        ("SELECT * FROM performance_schema.threads", ForbiddenStmt),
        ("SELECT * FROM sys.processlist", ForbiddenStmt),
        ("SELECT * FROM information_schema.tables", ForbiddenStmt),
        ("SELECT SLEEP(10) FROM t", ForbiddenFunc),
        ("SELECT BENCHMARK(1000000, 1) FROM t", ForbiddenFunc),
        ("SELECT CONNECTION_ID() FROM t", ForbiddenFunc),
        ("SELECT GET_LOCK('x', 10) FROM t", ForbiddenFunc),
        ("SELECT a FROM t; DROP TABLE t", ForbiddenStmt),
    ],
)
def test_mysql_side_effects_refused(sql, exc):
    with pytest.raises(exc):
        _v(sql)


def test_unparseable_mysql_only_forms_fail_closed():
    """sqlglot 不认识的写法（LOCK IN SHARE MODE / INTO OUTFILE）解析失败即拒。"""
    for sql in ("SELECT a FROM t LOCK IN SHARE MODE", "SELECT a FROM t INTO OUTFILE '/tmp/x'"):
        with pytest.raises(VangoghError):
            _v(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT /*+ MAX_EXECUTION_TIME(999999) */ a FROM t",
        "SELECT /*+ SET_VAR(sql_mode='NO_BACKSLASH_ESCAPES') */ a FROM t",
        "WITH c AS (SELECT /*+ MAX_EXECUTION_TIME(1) */ a FROM t) SELECT a FROM c",
        "SELECT a FROM t UNION SELECT /*+ SET_VAR(max_execution_time=0) */ b FROM t",
    ],
)
def test_caller_optimizer_hints_are_stripped(sql):
    """调用方提示能覆盖服务端超时 / 改写会话语义，一律剥掉。"""
    out = _v(sql).sql
    assert "/*+" not in out
    assert "MAX_EXECUTION_TIME" not in out.upper()
    assert "SET_VAR" not in out.upper()


# ---------------- 禁列：显式列清单 ----------------


def test_restricted_table_expands_explicit_column_list():
    out = _v("SELECT * FROM ads_order").sql
    assert "EXCLUDE" not in out.upper() and "EXCEPT" not in out.upper()
    assert "(SELECT `id`, `dt`, `channel` FROM ads_order) AS ads_order" in out


def test_restricted_table_without_column_list_fails_closed():
    with pytest.raises(RoleConfigIncomplete, match="未登记列清单"):
        validate_sql("SELECT id FROM ads_order", _ACL)


def test_all_columns_denied_fails_closed():
    acl = RoleACL(role_code="r", allowed_tables={"t": ["!a", "!b"]})
    with pytest.raises(RoleConfigIncomplete, match="全部列"):
        _v("SELECT 1 AS x FROM t", acl)


def test_empty_column_list_treated_as_unregistered():
    """columns_json 登记成 [] 不能让禁列被交集掉——与未登记一样 fail-closed。"""
    acl = RoleACL(role_code="r", allowed_tables={"ads_order": ["!gmv"]})
    with pytest.raises(RoleConfigIncomplete, match="未登记列清单"):
        validate_sql("SELECT x.gmv FROM (SELECT * FROM ads_order) x", acl, ordered_columns_by_table={"ads_order": []})
    with pytest.raises(ForbiddenColumn):
        validate_sql("SELECT gmv FROM ads_order", acl, columns_by_table={"ads_order": set()})


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM otherdb.t",
        "SELECT * FROM `otherdb`.`t`",
        "SELECT a FROM t JOIN otherdb.t AS x ON 1 = 1",
        "SELECT * FROM cat.otherdb.t",
    ],
)
def test_qualified_table_names_refused(sql):
    """表 ACL 只认表名，`其它库.同名表` 会读到只读账号可见的别的库。"""
    with pytest.raises(ForbiddenStmt, match="库名前缀"):
        _v(sql)


@pytest.mark.parametrize("flt", ['"channel" <> \'wx\'', "channel <> \"wx\""])
def test_row_filter_with_double_quotes_refused(flt):
    """存量 DuckDB 写法的双引号在 MySQL 下是字符串，过滤会静默失效，必须拒。

    行过滤是运营配的，报配置问题（fix_by=ops），而不是让模型改自己的 SQL。
    """
    acl = RoleACL(role_code="r", allowed_tables={"ads_order": ["*"]}, row_filters={"ads_order": flt})
    with pytest.raises(RoleConfigIncomplete, match="双引号"):
        _v("SELECT id FROM ads_order", acl)


def test_row_filter_still_applied_with_explicit_columns():
    acl = RoleACL(
        role_code="r",
        allowed_tables={"ads_order": ["!gmv"]},
        row_filters={"ads_order": "channel = 'wx'"},
    )
    out = _v("SELECT id FROM ads_order", acl).sql
    assert "WHERE channel = 'wx'" in out and "`gmv`" not in out


def test_unrestricted_role_sql_untouched_apart_from_limit():
    assert _v("SELECT a FROM t").sql == "SELECT a FROM t LIMIT 1000"


@pytest.fixture
def engine():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE ads_order(id INT, dt INT, gmv INT, real_pay INT, channel TEXT)")
    c.execute("CREATE TABLE t(a INT, b INT)")
    c.execute("INSERT INTO ads_order VALUES (1, 20260914, 100, 50, 'wx')")
    c.execute("INSERT INTO t VALUES (1, 2)")
    yield c
    c.close()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT gmv FROM ads_order JOIN t ON ads_order.id = t.a",  # 多表无前缀
        "SELECT a FROM t UNION SELECT gmv FROM ads_order",  # UNION 分支
        "WITH c AS (SELECT o.gmv AS g FROM ads_order o JOIN t ON o.id = t.a) SELECT g FROM c",
        "SELECT s.gmv FROM (SELECT * FROM ads_order) s",  # 派生表输出列
        "SELECT (SELECT max(gmv) FROM ads_order) AS m FROM t",  # 标量子查询
    ],
)
def test_denied_column_unreachable_in_every_shape(engine, sql):
    """检查层判得出就抛 FORBIDDEN_COLUMN；判不出的由显式列清单在引擎上拒绝。"""
    try:
        guarded = _v(sql)
    except ForbiddenColumn:
        return
    with pytest.raises(sqlite3.OperationalError, match="no such column"):
        engine.execute(guarded.sql).fetchall()


def test_allowed_columns_still_queryable_on_engine(engine):
    rows = engine.execute(_v("SELECT o.id, o.channel FROM ads_order o").sql).fetchall()
    assert rows == [(1, "wx")]
    rows = engine.execute(_v("SELECT * FROM ads_order").sql).fetchall()
    assert rows == [(1, 20260914, "wx")]


# ---------------- 模板：反斜杠 ----------------

_POLICY = RenderPolicy(allowed_identifiers=frozenset({"a", "b"}))


@pytest.mark.parametrize("value", ["\\' OR 1=1 -- ", "a\\b", "\\"])
def test_template_rejects_backslash_in_string_param(value):
    with pytest.raises(TemplateParamInvalid, match="反斜杠"):
        render_sql(
            "SELECT a FROM t WHERE b = '{{ v }}'",
            {"v": value},
            [{"name": "v", "type": "string"}],
            _POLICY,
            template_code="tpl",
        )


def test_legacy_template_rejects_backslash_too():
    with pytest.raises(TemplateParamInvalid, match="反斜杠"):
        render_sql(
            "SELECT a FROM t WHERE b = :v",
            {"v": "\\' OR 1=1 -- "},
            None,
            _POLICY,
            template_code="tpl",
        )


def test_template_quote_doubling_holds_under_mysql_parse():
    sql = render_sql(
        "SELECT a FROM t WHERE b = '{{ v }}'",
        {"v": "x' UNION SELECT phone FROM secret -- "},
        [{"name": "v", "type": "string"}],
        _POLICY,
        template_code="tpl",
    )
    assert _v(sql).tables == ["t"]
