"""sql_template 渲染安全内核单测。

这份文件的每一条都对应一个**实测确认过的**风险点，不是凭直觉列的边界。改动
template_render 时若这里变红，先确认不是把某道防护拆了：

* 值位置转义 vs 标识符白名单是两套机制，前者对后者无效（引号一包列名就变常量）
* ``finalize`` 只产出字面量内部文本，绝不能自己加引号（否则模板已有引号会双重包裹）
* ``E'...'`` 前缀会让反斜杠恢复转义能力，击穿"引号加倍"的防护 → R5
* ``trim_blocks`` 会吃掉 ``{% endfor %}`` 后的换行，把 ``GROUP BY x`` 和 ``ORDER BY``
  黏成一行 → 必须保持 False
"""
from __future__ import annotations

import pytest

from vangogh.common.errors import VangoghError
from vangogh.common.sql_guard import RoleACL, validate_sql
from vangogh.common.template_render import (
    RenderPolicy,
    detect_mode,
    lint_template,
    render_sql,
    sql_literal_body,
)

_COLS = frozenset({"term", "sku", "dt", "amount", "region_dept_name"})
_POLICY = RenderPolicy(allowed_identifiers=_COLS)
_DENY_POLICY = RenderPolicy(
    allowed_identifiers=_COLS, denied_identifiers=frozenset({"secret_score"})
)


def _rule(exc: VangoghError) -> str | None:
    return (exc.details or {}).get("rule")


# --- 值位置：字面量转义 ---------------------------------------------------


def test_value_escapes_single_quote() -> None:
    """只产出字面量内部文本，**不含**外层引号——证明 finalize 不会双重包裹。"""
    assert sql_literal_body("o'brien") == "o''brien"
    assert sql_literal_body(3) == "3"
    assert sql_literal_body(1.5) == "1.5"


def test_value_injection_contained_in_literal() -> None:
    sql = render_sql(
        "SELECT * FROM t WHERE dt >= '{{ d }}'",
        {"d": "2026-01-01' OR 1=1 --"},
        [{"name": "d", "type": "string"}],
        _POLICY,
        template_code="tpl",
    )
    assert sql.count("'") % 2 == 0
    assert "'2026-01-01'' OR 1=1 --'" in sql
    guarded = validate_sql(sql, RoleACL(role_code="r", allowed_tables={"t": ["*"]}))
    assert sorted(guarded.tables) == ["t"]


def test_array_direct_output_rejected() -> None:
    """杜绝旧实现的 '[''a'', ''b'']' 垃圾字面量（那是静默错值，不是报错）。"""
    with pytest.raises(VangoghError) as ei:
        lint_template(
            "SELECT '{{ lst }}'",
            [{"name": "lst", "type": "array", "items_type": "string"}],
            template_code="tpl",
        )
    assert _rule(ei.value) == "R6"


def test_estring_prefix_rejected() -> None:
    """R5 回归红线：E'...' 里反斜杠是转义字符，实测可绕过谓词完成注入。"""
    for prefix in ("E", "U&"):
        with pytest.raises(VangoghError) as ei:
            lint_template(
                f"SELECT * FROM t WHERE a = {prefix}'{{{{ v }}}}'",
                [{"name": "v", "type": "string"}],
                template_code="tpl",
            )
        assert _rule(ei.value) == "R5"


# --- 标识符位置：白名单 ---------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        "1 FROM x JOIN secret_tbl ON 1=1 --",
        "term, secret_score",
        "(SELECT 1)",
        "no_such_column_xyz",
        "term)--",
    ],
)
def test_identifier_whitelist_rejects_injection(payload: str) -> None:
    """标识符位置的注入必须在渲染层被拦——validate_sql 兜不住这类（见 test_sql_guard）。"""
    with pytest.raises(VangoghError) as ei:
        render_sql(
            "SELECT * FROM t GROUP BY {% for c in cols %}{{ c }}{% endfor %}",
            {"cols": [payload]},
            [{"name": "cols", "type": "array", "items_type": "string"}],
            _POLICY,
            template_code="tpl",
        )
    assert ei.value.code == "TEMPLATE_PARAM_INVALID"


def test_identifier_denied_column_rejected() -> None:
    """禁列取全局并集：即便它在某张可见表里真实存在，也进不了白名单。"""
    policy = RenderPolicy(
        allowed_identifiers=_COLS | {"secret_score"},
        denied_identifiers=frozenset({"secret_score"}),
    )
    # allowed_identifiers 已由 _build_render_policy 扣除 denied；这里模拟"漏扣"的
    # 情况，确认 enum 分支也会二次扣除
    with pytest.raises(VangoghError):
        render_sql(
            "SELECT {{ c }} FROM t",
            {"c": "secret_score"},
            [{"name": "c", "type": "string", "enum": ["secret_score", "term"]}],
            policy,
            template_code="tpl",
        )


def test_identifier_enum_overrides_universe() -> None:
    """enum 经运营审核，可信度高于表元数据——不与列宇宙取交集。"""
    sql = render_sql(
        "SELECT {{ c }} FROM t",
        {"c": "col_not_in_meta"},
        [{"name": "c", "type": "string", "enum": ["col_not_in_meta"]}],
        _DENY_POLICY,
        template_code="tpl",
    )
    assert "SELECT col_not_in_meta FROM t" in sql


def test_identifier_whitelist_unavailable() -> None:
    """列宇宙为空（表元数据没登记）时 fail-closed，且错误要指向治理动作。"""
    with pytest.raises(VangoghError) as ei:
        render_sql(
            "SELECT {{ c }} FROM t",
            {"c": "term"},
            [{"name": "c", "type": "string"}],
            RenderPolicy(),
            template_code="tpl",
        )
    assert ei.value.code == "TEMPLATE_IDENTIFIER_WHITELIST_UNAVAILABLE"


def test_loop_source_identifier_is_validated() -> None:
    """循环变量回溯：{% for c in cols %}{{ c }} 里要约束的是 cols 而非 c。"""
    plan = lint_template(
        "SELECT * FROM t GROUP BY {% for c in cols %}{{ c }}{% endfor %}",
        [{"name": "cols", "type": "array", "items_type": "string"}],
        template_code="tpl",
    )
    assert plan.identifier_params == frozenset({"cols"})


# --- R4：声明与位置不一致 -------------------------------------------------


def test_identifier_param_wrapped_in_quotes_rejected() -> None:
    with pytest.raises(VangoghError) as ei:
        lint_template(
            "SELECT * FROM t WHERE a = '{{ c }}'",
            [{"name": "c", "type": "string", "identifier": True}],
            template_code="tpl",
        )
    assert _rule(ei.value) == "R4"


def test_value_param_in_bare_position_rejected() -> None:
    with pytest.raises(VangoghError) as ei:
        lint_template(
            "SELECT {{ v }} FROM t",
            [{"name": "v", "type": "string", "identifier": False}],
            template_code="tpl",
        )
    assert _rule(ei.value) == "R4"


def test_numeric_param_declared_identifier_rejected() -> None:
    with pytest.raises(VangoghError) as ei:
        lint_template(
            "SELECT {{ n }} FROM t",
            [{"name": "n", "type": "integer", "identifier": True}],
            template_code="tpl",
        )
    assert _rule(ei.value) == "R4"


# --- 裸数值位置 -----------------------------------------------------------
# 曾经无引号的 {{ n }} 一律当列名，INTERVAL {{ months }} MONTH 传整数必报"标识符必须是
# 字符串"、传字符串又过不了 integer 校验——模板必然执行失败。现在按数值输出且自带分隔。


def test_bare_integer_renders_as_number_without_whitelist() -> None:
    tpl = "SELECT * FROM t WHERE dt >= CURRENT_DATE - INTERVAL {{ m }} MONTH LIMIT {{ k }}"
    schema = [{"name": "m", "type": "integer"}, {"name": "k", "type": "int", "identifier": False}]
    plan = lint_template(tpl, schema, template_code="tpl")
    assert plan.bare_numeric_params == frozenset({"m", "k"})
    assert plan.identifier_params == frozenset()
    # 不依赖列白名单：空 policy 也能渲染
    out = render_sql(tpl, {"m": 6, "k": 10}, schema, RenderPolicy(), template_code="tpl")
    assert out.endswith("INTERVAL  6  MONTH LIMIT  10 ")


@pytest.mark.parametrize(
    ("tpl", "value", "expected"),
    [
        # 负数加括号：否则 -5 与前面的 - 拼成 -- 注释，把后半行吃掉
        ("SELECT a -{{ n }} FROM t WHERE x=1", -5, "SELECT a - (-5)  FROM t WHERE x=1"),
        # 跨 block 边界的粘连静态看不到，靠渲染期分隔兜住
        (
            "SELECT a -{% if n %}{{ n }}{% endif %} FROM t",
            -5,
            "SELECT a - (-5)  FROM t",
        ),
        ("SELECT a -{# c #}{{ n }} FROM t", -5, "SELECT a - (-5)  FROM t"),
        ("SELECT a - {{- n }} FROM t", -5, "SELECT a - (-5)  FROM t"),
        # 不会悄悄拼成另一个列名
        ("SELECT col{{ n }} FROM t", 5, "SELECT col 5  FROM t"),
        ("SELECT {{ n }}{{ n }} FROM t", 5, "SELECT  5  5  FROM t"),
    ],
)
def test_bare_numeric_is_self_delimiting(tpl: str, value: int, expected: str) -> None:
    schema = [{"name": "n", "type": "integer"}]
    assert render_sql(tpl, {"n": value}, schema, RenderPolicy(), template_code="tpl") == expected


def test_bare_number_float_and_condition() -> None:
    tpl = "SELECT amount * {{ r }} FROM t{% if r > 0 %} WHERE amount > {{ r }}{% endif %}"
    schema = [{"name": "r", "type": "number"}]
    out = render_sql(tpl, {"r": 0.5}, schema, RenderPolicy(), template_code="tpl")
    assert out == "SELECT amount *  0.5  FROM t WHERE amount >  0.5 "
    out = render_sql(tpl, {"r": -0.5}, schema, RenderPolicy(), template_code="tpl")
    assert out == "SELECT amount *  (-0.5)  FROM t"


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_bare_number_non_finite_rejected(value: float) -> None:
    with pytest.raises(VangoghError):
        render_sql(
            "SELECT * FROM t LIMIT {{ r }}",
            {"r": value},
            [{"name": "r", "type": "number"}],
            RenderPolicy(),
            template_code="tpl",
        )


def test_legacy_numeric_negative_and_non_finite() -> None:
    """legacy 的 :name 同样把数值无引号输出：负数加括号，nan 拒绝并点名参数。"""
    out = render_sql("SELECT a -:n FROM t WHERE r=1", {"n": -5}, [{"name": "n"}], _POLICY)
    assert out == "SELECT a -(-5) FROM t WHERE r=1"
    with pytest.raises(VangoghError) as ei:
        render_sql(
            "SELECT * FROM t LIMIT :r", {"r": float("nan")}, [{"name": "r"}], _POLICY,
            template_code="tpl",
        )
    assert ei.value.details["param"] == "r"
    assert ei.value.details["template_code"] == "tpl"


@pytest.mark.parametrize("value", ["6; DROP TABLE t", "6", True])
def test_bare_integer_rejects_non_int(value: object) -> None:
    with pytest.raises(VangoghError):
        render_sql(
            "SELECT * FROM t LIMIT {{ n }}",
            {"n": value},
            [{"name": "n", "type": "integer"}],
            RenderPolicy(),
            template_code="tpl",
        )


def test_numeric_both_bare_and_quoted_rejected() -> None:
    with pytest.raises(VangoghError) as ei:
        lint_template(
            "SELECT * FROM t WHERE a = '{{ n }}' LIMIT {{ n }}",
            [{"name": "n", "type": "integer"}],
            template_code="tpl",
        )
    assert _rule(ei.value) == "R9"


def test_quoted_numeric_unchanged() -> None:
    """引号内的数值不加分隔：财务模板 INTERVAL '{{ months }}' MONTH 仍渲染成 '6'。"""
    tpl = "SELECT * FROM t WHERE dt >= CURRENT_DATE - INTERVAL '{{ m }}' MONTH"
    out = render_sql(tpl, {"m": 6}, [{"name": "m", "type": "integer"}], RenderPolicy())
    assert out.endswith("INTERVAL '6' MONTH")


def test_list_typed_param_direct_output_rejected() -> None:
    with pytest.raises(VangoghError) as ei:
        lint_template("SELECT {{ cols }} FROM t", [{"name": "cols", "type": "list"}])
    assert _rule(ei.value) == "R6"


def test_numeric_items_loop_still_identifier() -> None:
    """数组循环变量回溯到数组参数，仍按标识符处理（本次不放开）。"""
    plan = lint_template(
        "SELECT {% for c in cols %}{{ c }}{% endfor %} FROM t",
        [{"name": "cols", "type": "array", "items_type": "integer"}],
        template_code="tpl",
    )
    assert plan.identifier_params == frozenset({"cols"})
    assert plan.bare_numeric_params == frozenset()


def test_undeclared_identifier_flag_infers_from_ast() -> None:
    """现网模板没有 identifier 声明——位置以 AST 为准，否则这个修复修不动任何东西。"""
    plan = lint_template(
        "SELECT {{ c }} FROM t WHERE a = '{{ v }}'",
        [{"name": "c", "type": "string"}, {"name": "v", "type": "string"}],
        template_code="tpl",
    )
    assert plan.identifier_params == frozenset({"c"})
    assert plan.value_params == frozenset({"v"})


# --- 沙箱边界（R1/R2） ---------------------------------------------------


@pytest.mark.parametrize(
    "tpl",
    [
        "SELECT 1 {% include 'x.sql' %}",
        "{% import 'x.sql' as y %}SELECT 1",
        "{% extends 'x.sql' %}",
    ],
)
def test_include_import_extends_rejected(tpl: str) -> None:
    """无 loader 时 Jinja 抛的是裸 TypeError（→ 500）；必须在 lint 阶段给 4xx。"""
    with pytest.raises(VangoghError) as ei:
        lint_template(tpl, [{"name": "v", "type": "string"}], template_code="tpl")
    assert ei.value.code == "TEMPLATE_UNSAFE"


@pytest.mark.parametrize(
    "tpl,rule",
    [
        ("SELECT '{{ v | upper }}'", "R1"),
        ("SELECT '{{ v.upper() }}'", "R1"),
        ("SELECT '{{ v.__class__ }}'", "R1"),
        ("{% set z = v %}SELECT '{{ z }}'", "R1"),
        ("SELECT {% for i in range(3) %}{{ i }}{% endfor %}", "R1"),
        ("{% for x in 'abc' %}{{ x }}{% endfor %}", "R2"),
        ("SELECT '{{ nope }}'", "R1"),
    ],
)
def test_expression_shapes_rejected(tpl: str, rule: str) -> None:
    """SandboxedEnvironment 只挡 dunder——普通方法调用与过滤器要靠节点白名单。"""
    with pytest.raises(VangoghError) as ei:
        lint_template(tpl, [{"name": "v", "type": "string"}], template_code="tpl")
    assert _rule(ei.value) == rule


def test_range_is_not_available_as_global() -> None:
    """env.globals 默认带 range；不 clear 的话 {% for i in range(3) %} 是可用的。"""
    from vangogh.common.template_render import build_env

    assert build_env().globals == {}


# --- 缺参数与静默错值 ---------------------------------------------------


def test_strict_undefined_missing_required() -> None:
    with pytest.raises(VangoghError) as ei:
        render_sql(
            "SELECT * FROM t WHERE a = '{{ v }}'",
            {},
            [{"name": "v", "type": "string", "required": True}],
            _POLICY,
            template_code="tpl",
        )
    assert ei.value.code == "TEMPLATE_PARAM_INVALID"


def test_omitted_optional_falsy_in_if_but_errors_on_output() -> None:
    """可选参数不传：{% if %} 要能正常判假，但落到输出位置必须报错。

    原生 Undefined 做不到前者，StrictUndefined 做不到后者——所以有 OMITTED 哨兵。
    生成 ``dt = ''`` 这种静默错值比报错坏得多。
    """
    schema = [
        {"name": "latest", "type": "boolean", "default": True},
        {"name": "dt", "type": "string"},
    ]
    tpl = "SELECT 1 {% if latest %}AND dt=(SELECT MAX(dt) FROM t){% else %}AND dt='{{ dt }}'{% endif %}"
    # latest=True：走 if 分支，dt 未提供也不该炸
    assert "MAX(dt)" in render_sql(tpl, {}, schema, _POLICY, template_code="tpl")
    # latest=False：落到 {{ dt }} 输出位置 → 必须报错而不是渲染成 ''
    with pytest.raises(VangoghError) as ei:
        render_sql(tpl, {"latest": False}, schema, _POLICY, template_code="tpl")
    assert ei.value.code == "TEMPLATE_PARAM_INVALID"


def test_empty_unguarded_array_rejected() -> None:
    """IN () 被 sqlglot 放行、只有 DuckDB 才报错——不拦就会给出指向错地方的报错。"""
    with pytest.raises(VangoghError) as ei:
        render_sql(
            "SELECT * FROM t WHERE a IN ({% for x in lst %}'{{ x }}'{% endfor %})",
            {"lst": []},
            [{"name": "lst", "type": "array", "items_type": "string"}],
            _POLICY,
            template_code="tpl",
        )
    assert ei.value.code == "TEMPLATE_PARAM_INVALID"


def test_empty_guarded_array_allowed() -> None:
    sql = render_sql(
        "SELECT 1 {% if lst %}AND a IN ({% for x in lst %}'{{ x }}'{% endfor %}){% endif %}",
        {"lst": []},
        [{"name": "lst", "type": "array", "items_type": "string"}],
        _POLICY,
        template_code="tpl",
    )
    assert "IN (" not in sql


def test_if_guard_on_bare_name_is_detected() -> None:
    """{% if lst %} 的 test 就是一个裸 Name 节点。

    Jinja 的 find_all 不含自身——直接用它会让所有"单名条件"守卫失效，把被正确守卫的
    数组误判成无守卫（现网 8 个数组参数会集体误报）。
    """
    plan = lint_template(
        "SELECT 1 {% if lst %}{% for x in lst %}'{{ x }}'{% endfor %}{% endif %}",
        [{"name": "lst", "type": "array", "items_type": "string"}],
        template_code="tpl",
    )
    assert plan.loop_sources == {"lst": True}


def test_array_items_cap() -> None:
    with pytest.raises(VangoghError):
        render_sql(
            "SELECT * FROM t WHERE a IN ({% for x in lst %}'{{ x }}'{% endfor %})",
            {"lst": [str(i) for i in range(5)]},
            [{"name": "lst", "type": "array", "items_type": "string"}],
            RenderPolicy(allowed_identifiers=_COLS, max_array_items=3),
            template_code="tpl",
        )


def test_unknown_param_key_rejected() -> None:
    """静默丢弃会让 typo 表现为"参数没生效"，排查成本极高。"""
    with pytest.raises(VangoghError) as ei:
        render_sql(
            "SELECT * FROM t WHERE a = '{{ v }}'",
            {"v": "x", "vv": "typo"},
            [{"name": "v", "type": "string"}],
            _POLICY,
            template_code="tpl",
        )
    assert ei.value.code == "TEMPLATE_PARAM_INVALID"
    assert "vv" in ei.value.message


@pytest.mark.parametrize(
    "ptype,value",
    [("integer", "3"), ("integer", True), ("string", 3), ("array", "a"), ("boolean", 1)],
)
def test_type_mismatch_rejected(ptype: str, value: object) -> None:
    with pytest.raises(VangoghError):
        render_sql(
            "SELECT * FROM t WHERE a = '{{ v }}'",
            {"v": value},
            [{"name": "v", "type": ptype}],
            _POLICY,
            template_code="tpl",
        )


# --- legacy 模式：零行为变化 ---------------------------------------------


def test_detect_mode() -> None:
    assert detect_mode("SELECT :a") == "legacy"
    assert detect_mode("SELECT {{ a }}") == "jinja"
    assert detect_mode("SELECT {% if a %}1{% endif %}") == "jinja"
    assert detect_mode("SELECT {# c #}") == "jinja"


def test_legacy_mode_does_not_enter_jinja(monkeypatch: pytest.MonkeyPatch) -> None:
    """老模板连 Jinja 编译器都不进——"零行为变化"的最强保证。

    断言的是 ``_RENDER_ENV.from_string`` 一次都没被调用（那是编译入口）。
    必须先清缓存，否则命中缓存会让这条断言变得空洞。
    """
    import vangogh.common.template_render as tr

    tr._analyze_cached.cache_clear()

    def _boom(*_a: object, **_k: object) -> None:
        raise AssertionError("legacy 模板不应进入 Jinja 编译器")

    monkeypatch.setattr(tr._RENDER_ENV, "from_string", _boom)
    out = render_sql("SELECT * FROM t WHERE a = :v", {"v": "x"}, [], _POLICY, template_code="tpl")
    assert out == "SELECT * FROM t WHERE a = 'x'"


def test_analyze_is_cached_but_errors_are_not(monkeypatch: pytest.MonkeyPatch) -> None:
    """同一份 (正文, schema) 只 lint + 编译一次；抛错路径不进缓存。

    抛错不缓存这一点要紧：不安全模板每次调用都要重新报错，错误信息里的
    template_code 才会跟着当次调用走，而不是被第一次的调用方名字钉住。
    """
    import vangogh.common.template_render as tr

    tr._analyze_cached.cache_clear()
    schema = [{"name": "v", "type": "string"}]
    tpl = "SELECT * FROM t WHERE a = '{{ v }}'"

    calls = {"n": 0}
    real_lint = tr.lint_template

    def _counting(*a: object, **k: object) -> object:
        calls["n"] += 1
        return real_lint(*a, **k)

    monkeypatch.setattr(tr, "lint_template", _counting)
    for _ in range(5):
        render_sql(tpl, {"v": "x"}, schema, _POLICY, template_code="tpl")
    assert calls["n"] == 1, "同一模板应只分析一次"

    # 不安全模板：每次都要重新分析并报错（异常不进缓存）
    calls["n"] = 0
    bad = "SELECT * FROM t WHERE a = E'{{ v }}'"
    for _ in range(3):
        with pytest.raises(VangoghError):
            render_sql(bad, {"v": "x"}, schema, _POLICY, template_code="tpl")
    assert calls["n"] == 3


def test_identifier_whitelist_needed() -> None:
    """决定"要不要为这次渲染去查 tables_meta"：legacy 与全带 enum 的都不需要。"""
    from vangogh.common.template_render import identifier_whitelist_needed

    plan_legacy, _ = __import__(
        "vangogh.common.template_render", fromlist=["analyze"]
    ).analyze("SELECT * FROM t WHERE a = :v", [{"name": "v"}], template_code="t")
    assert identifier_whitelist_needed(plan_legacy) is False

    plan_bare, _ = __import__(
        "vangogh.common.template_render", fromlist=["analyze"]
    ).analyze("SELECT {{ c }} FROM t", [{"name": "c"}], template_code="t")
    assert identifier_whitelist_needed(plan_bare) is True

    plan_enum, _ = __import__(
        "vangogh.common.template_render", fromlist=["analyze"]
    ).analyze("SELECT {{ c }} FROM t", [{"name": "c", "enum": ["term"]}], template_code="t")
    assert identifier_whitelist_needed(plan_enum) is False

    plan_value, _ = __import__(
        "vangogh.common.template_render", fromlist=["analyze"]
    ).analyze("SELECT * FROM t WHERE a = '{{ v }}'", [{"name": "v"}], template_code="t")
    assert identifier_whitelist_needed(plan_value) is False


def test_legacy_leftover_placeholder_reported() -> None:
    """未替换的 :占位符会一路走到 validate_sql，报出一个指向错地方的解析错误。"""
    with pytest.raises(VangoghError) as ei:
        render_sql(
            "SELECT * FROM t WHERE dt = :dt",
            {},
            [{"name": "dt", "type": "string"}],
            _POLICY,
            template_code="tpl",
        )
    assert ei.value.code == "TEMPLATE_PARAM_INVALID"


def test_jinja_leftover_colon_param_rejected() -> None:
    with pytest.raises(VangoghError) as ei:
        lint_template(
            "SELECT '{{ v }}' AND dt = :dt",
            [{"name": "v", "type": "string"}, {"name": "dt", "type": "string"}],
            template_code="tpl",
        )
    assert _rule(ei.value) == "R7"


def test_jinja_requires_params_schema() -> None:
    with pytest.raises(VangoghError) as ei:
        render_sql("SELECT '{{ v }}'", {"v": "x"}, [], _POLICY, template_code="tpl")
    assert ei.value.code == "TEMPLATE_SCHEMA_REQUIRED"


def test_jinja_can_be_disabled_for_incident_response() -> None:
    """应急降级：改 config.ini + 重启即可止血，不必回滚代码。"""
    with pytest.raises(VangoghError) as ei:
        render_sql(
            "SELECT '{{ v }}'",
            {"v": "x"},
            [{"name": "v", "type": "string"}],
            RenderPolicy(allowed_identifiers=_COLS, jinja_enabled=False),
            template_code="tpl",
        )
    assert ei.value.code == "TEMPLATE_ENGINE_DISABLED"


def test_jinja_syntax_error_is_4xx() -> None:
    with pytest.raises(VangoghError) as ei:
        lint_template(
            "SELECT {% for x in lst %}'{{ x }}'",
            [{"name": "lst", "type": "array"}],
            template_code="tpl",
        )
    assert ei.value.code == "TEMPLATE_RENDER_FAILED"
    assert ei.value.http_status < 500


def test_rendered_size_cap() -> None:
    with pytest.raises(VangoghError):
        render_sql(
            "SELECT '{{ v }}'",
            {"v": "x" * 100},
            [{"name": "v", "type": "string"}],
            RenderPolicy(allowed_identifiers=_COLS, max_rendered_chars=50),
            template_code="tpl",
        )


# --- 排版：SQL 里换行有语法意义 -------------------------------------------


def test_newline_after_block_is_preserved() -> None:
    """trim_blocks 会把 "GROUP BY x" 和 "ORDER BY" 黏成 "GROUP BY xORDER BY"。

    实测两个现网模板正是这个写法，开了 trim_blocks 直接 SQL 解析失败。
    """
    sql = render_sql(
        "GROUP BY {% for c in cols %}{{ c }}{% endfor %}\nORDER BY term",
        {"cols": ["term"]},
        [{"name": "cols", "type": "array", "items_type": "string"}],
        _POLICY,
        template_code="tpl",
    )
    assert "GROUP BY term\nORDER BY term" in sql


# --- 值位置的可选值校验 ------------------------------------

_SIDE_SCHEMA = [{"name": "cost_side", "type": "string", "enum": ["operations", "market"], "default": "market"}]
_SIDE_TPL = (
    "SELECT * FROM t WHERE side = "
    "{% if cost_side == 'operations' %}'ops_cost'{% else %}'mkt_cost'{% endif %} AND tag = '{{ cost_side }}'"
)


def test_value_param_outside_enum_is_rejected_not_silently_defaulted() -> None:
    """把 operations 写成 ops：以前不报错，命中 else 分支，静默按 market 口径出数。"""
    with pytest.raises(VangoghError) as ei:
        render_sql(_SIDE_TPL, {"cost_side": "ops"}, _SIDE_SCHEMA, _POLICY, template_code="tpl")
    err = ei.value
    assert err.code == "TEMPLATE_PARAM_INVALID" and err.details["param"] == "cost_side"
    assert err.details["allowed_sample"] == ["market", "operations"]


def test_value_param_inside_enum_and_default_still_render() -> None:
    assert "'ops_cost'" in render_sql(_SIDE_TPL, {"cost_side": "operations"}, _SIDE_SCHEMA, _POLICY, template_code="t")
    assert "'mkt_cost'" in render_sql(_SIDE_TPL, {}, _SIDE_SCHEMA, _POLICY, template_code="t")
    # 没声明 enum 的参数不受影响；可选参数不传也不受影响
    schema = [{"name": "d", "type": "string"}, {"name": "k", "type": "string", "enum": ["a"]}]
    sql = render_sql("SELECT * FROM t WHERE dt = '{{ d }}'{% if k %} AND k = '{{ k }}'{% endif %}",
                     {"d": "anything"}, schema, _POLICY, template_code="t")
    assert "'anything'" in sql and " AND k" not in sql


def test_array_param_enum_checks_each_item() -> None:
    schema = [{"name": "skus", "type": "array", "enum": ["a", "b"]}]
    tpl = "SELECT * FROM t WHERE 1=1 {% if skus %}AND sku IN ({% for s in skus %}'{{ s }}'{% if not loop.last %},{% endif %}{% endfor %}){% endif %}"
    assert "'a','b'" in render_sql(tpl, {"skus": ["a", "b"]}, schema, _POLICY, template_code="t").replace(" ", "")
    with pytest.raises(VangoghError) as ei:
        render_sql(tpl, {"skus": ["a", "zzz"]}, schema, _POLICY, template_code="t")
    assert ei.value.code == "TEMPLATE_PARAM_INVALID"


def test_legacy_template_checks_enum_too() -> None:
    schema = [{"name": "side", "type": "string", "enum": ["operations", "market"]}]
    assert "'market'" in render_sql("SELECT * FROM t WHERE s = :side", {"side": "market"}, schema, _POLICY, template_code="t")
    with pytest.raises(VangoghError) as ei:
        render_sql("SELECT * FROM t WHERE s = :side", {"side": "ops"}, schema, _POLICY, template_code="t")
    assert ei.value.code == "TEMPLATE_PARAM_INVALID"


def test_schema_default_must_be_inside_enum() -> None:
    from vangogh.common.asset_validation import validate_params_schema

    ok = {"sql": "SELECT '{{ a }}'", "params_schema": [{"name": "a", "type": "string", "enum": ["x", "y"], "default": "x"}]}
    validate_params_schema(ok)
    bad = {"sql": "SELECT '{{ a }}'", "params_schema": [{"name": "a", "type": "string", "enum": ["x", "y"], "default": "z"}]}
    with pytest.raises(VangoghError) as ei:
        validate_params_schema(bad)
    assert "不在 .enum 可选值内" in ei.value.message
