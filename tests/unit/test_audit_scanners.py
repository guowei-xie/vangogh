"""审计扫描器回归测试。

``skills/vangogh-operate/scripts/audit.py`` 不在 ``vangogh`` 包内（它随 skill 发布），
故按文件路径动态加载该模块。三个扫描器都接受注入式 ``request_get`` 回调，这里用内存版
``make_request_get`` 喂内置资产 / manifest，无需真实后台。

用例直接复刻线上审计暴露的误报（F1~F5），既验证误报被消除，也用对照组守住"真问题仍报"的下界。
"""
from __future__ import annotations

import importlib.util
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

_AUDIT_PATH = (
    Path(__file__).resolve().parents[2]
    / "skills"
    / "vangogh-operate"
    / "scripts"
    / "audit.py"
)
_spec = importlib.util.spec_from_file_location("audit_under_test", _AUDIT_PATH)
assert _spec and _spec.loader
audit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(audit)


# --------------------------------------------------------------------------- #
# 内存版 request_get
# --------------------------------------------------------------------------- #
RequestGet = Callable[[str], Any]

_LIST_PATHS = {
    "/metrics": "metric",
    "/methods": "method",
    "/sql-templates": "sql_template",
    "/system-prompts": "system_prompt",
    "/workflows": "workflow",
    "/tables": "table_doc",
}
_DETAIL_PREFIX = {
    "/metrics/": "metric",
    "/methods/": "method",
    "/sql-templates/": "sql_template",
    "/system-prompts/": "system_prompt",
    "/workflows/": "workflow",
}


def make_request_get(
    *,
    assets: dict[str, list[dict[str, Any]]] | None = None,
    role_packs: list[dict[str, Any]] | None = None,
    manifests: dict[tuple[str, str], dict[str, Any]] | None = None,
    table_columns: dict[str, list[str]] | None = None,
) -> RequestGet:
    assets = assets or {}
    role_packs = role_packs or []
    manifests = manifests or {}
    table_columns = table_columns or {}

    def _find(kind: str, key: str) -> dict[str, Any] | None:
        for a in assets.get(kind, []):
            if str(a.get("id")) == key or a.get("code") == key or a.get("table_name") == key:
                return a
        return None

    def request_get(path: str) -> Any:
        if path in _LIST_PATHS:
            return assets.get(_LIST_PATHS[path], [])
        if path == "/role-packs":
            return role_packs
        if path.startswith("/role-packs/"):
            rest = path[len("/role-packs/") :]
            if "/versions/" in rest and rest.endswith("/manifest"):
                code, tail = rest.split("/versions/", 1)
                version = tail[: -len("/manifest")]
                return manifests.get((code, version), {})
            return next((rp for rp in role_packs if rp.get("code") == rest), {})
        if path.startswith("/_introspect/duckdb/tables/"):
            name = path[len("/_introspect/duckdb/tables/") :]
            return {"columns": [{"name": c} for c in table_columns.get(name, [])]}
        if path.startswith("/tables/"):
            return _find("table_doc", path[len("/tables/") :])
        for pref, kind in _DETAIL_PREFIX.items():
            if path.startswith(pref):
                return _find(kind, path[len(pref) :])
        return None

    return request_get


def _finding_codes(findings: list[dict]) -> set[str]:
    out: set[str] = set()
    for f in findings:
        out.update(part.strip() for part in (f.get("code") or "").replace("~", ",").split(","))
    return out


def _categories(findings: list[dict[str, Any]]) -> set[str]:
    return {f["category"] for f in findings}


def _released_rp() -> list[dict[str, Any]]:
    """单版本已发布角色包，供需要 manifest 引用的用例复用。"""
    return [{"code": "rp", "current_version": "v1", "versions": [{"version": "v1", "status": "released"}]}]


# --------------------------------------------------------------------------- #
# F1 — manifest key 容错（sql_templates vs sql_template_codes）
# --------------------------------------------------------------------------- #
def test_f1_sql_template_in_manifest_not_orphaned() -> None:
    rg = make_request_get(
        assets={
            "sql_template": [
                {"id": 1, "code": "sql_market_actual", "name": "派生", "sql": "select 1"}
            ]
        },
        role_packs=_released_rp(),
        # manifest 只有 sql_templates 字典列表，没有 sql_template_codes —— 即线上真实形态
        manifests={("rp", "v1"): {"sql_templates": [{"id": "sql_market_actual", "sql": "select 1"}]}},
    )
    findings = audit.audit_references(rg, ["sql_template"], show_orphaned=True, show_broken=False)
    assert "orphan" not in _categories(findings)


def test_f1_unreferenced_sql_template_still_orphaned() -> None:
    rg = make_request_get(
        assets={"sql_template": [{"id": 1, "code": "sql_lonely", "name": "x", "sql": "select 1"}]},
        role_packs=_released_rp(),
        manifests={("rp", "v1"): {"sql_templates": [{"id": "sql_other", "sql": "select 2"}]}},
    )
    findings = audit.audit_references(rg, ["sql_template"], show_orphaned=True, show_broken=False)
    assert any(f["category"] == "orphan" and f["code"] == "sql_lonely" for f in findings)


def test_f1_l3_elevation_reads_sql_templates_key() -> None:
    sql_a = "select a, b, c from t where x = 1 group by a, b, c order by a"
    sql_b = "select a, b, c from t where x = 2 group by a, b, c order by a"
    rg = make_request_get(
        assets={
            "sql_template": [
                {"id": 1, "code": "sql_a", "name": "A", "sql": sql_a},
                {"id": 2, "code": "sql_b", "name": "B", "sql": sql_b},
            ]
        },
        role_packs=_released_rp(),
        manifests={
            ("rp", "v1"): {"sql_templates": [{"id": "sql_a"}, {"id": "sql_b"}]}
        },
    )
    findings = audit.audit_duplicates(rg, ["sql_template"], similarity=0.6)
    dups = [f for f in findings if f["category"] == "duplicate"]
    assert dups, "近乎相同的两个 SQL 应触发 L2"
    assert any(f["suggestion"].get("layer") == "L3_manifest_co_occurrence" for f in dups)


# --------------------------------------------------------------------------- #
# F2 — broken_ref 只认像真 code 的引用
# --------------------------------------------------------------------------- #
def test_f2_kind_name_and_wildcard_not_broken_ref() -> None:
    rg = make_request_get(
        assets={
            "sql_template": [
                {"id": 1, "code": "sql_x", "name": "x", "sql": "-- 按平台 sql_template 引擎语法替换\nselect 1"}
            ],
            "system_prompt": [
                {"id": 2, "code": "role__system_prompt", "name": "p", "content": "可用指标 `mq_ecom_*` 系列"}
            ],
        }
    )
    findings = audit.audit_references(rg, ["sql_template", "system_prompt"], show_broken=True)
    assert "broken_ref" not in _categories(findings)


def test_f2_real_dangling_code_still_broken_ref() -> None:
    rg = make_request_get(
        assets={
            "metric": [{"id": 1, "code": "mq_real", "name": "r", "definition": "ok"}],
            "method": [
                {"id": 2, "code": "mth_x", "name": "m", "description": "见 mq_does_not_exist 口径", "script_example": ""}
            ],
        }
    )
    findings = audit.audit_references(rg, ["metric", "method"], show_broken=True)
    broken = [f for f in findings if f["category"] == "broken_ref"]
    assert broken and "mq_does_not_exist" in broken[0]["evidence"][0]["missing_codes"]


# --------------------------------------------------------------------------- #
# F3 — param_unbound 的绑定形态 + 模板渲染层检查
#
# 这一段守两件事：
# 1. param_unbound 必须按**每个 kind 真实的参数绑定形态**去扫。sql_template.sql 是模板
#    （认 :name / {name} / Jinja2），method.script_example 不是模板（只认
#    params["x"] / params.get("x")）——拿模板占位符正则去扫 Python 参考代码，
#    f-string 与字典字面量会被整批误抽，这正是线上两条误报的成因。
# 2. 模板渲染层的三条检查随 audit.SUPPORTED_TEMPLATE_ENGINES 自动启停。断言写成条件
#    形式，这样平台引擎能力变化时（翻那一个常量）测试不会红。
# --------------------------------------------------------------------------- #
def test_f3_jinja_params_not_unbound_but_engine_flagged() -> None:
    sql = (
        "select {{ date_col }} from t "
        "where g in ({% for v in user_group_list %}'{{ v }}'{% endfor %})"
    )
    rg = make_request_get(
        assets={
            "sql_template": [
                {
                    "id": 1,
                    "code": "sql_jinja",
                    "name": "j",
                    "sql": sql,
                    "params_schema": [{"name": "date_col"}, {"name": "user_group_list"}],
                }
            ]
        }
    )
    findings = audit.audit_references(rg, ["sql_template"])
    assert "param_unbound" not in _categories(findings)
    # 引擎已声明支持 Jinja2 → 不该再报"跑不起来"
    assert "jinja2" in audit.SUPPORTED_TEMPLATE_ENGINES
    assert "template_unrenderable" not in _categories(findings)


def test_f3_jinja_string_literal_in_condition_not_param() -> None:
    """for 过滤与 if 条件里的字符串字面量是常量，不能被抽成「正文里出现的参数」。"""
    sql = (
        "select {% for c in group_by_cols if c != 'pay_month' %}{{ c }}, {% endfor %}x from t "
        "{% if family == \"入学档案\" %}where 1=1{% elif family == 'other_val' %}where 2=2{% endif %}"
    )
    rg = make_request_get(
        assets={
            "sql_template": [
                {
                    "id": 1,
                    "code": "sql_lit",
                    "name": "l",
                    "sql": sql,
                    "params_schema": [
                        {"name": "group_by_cols", "type": "array", "enum": ["a"]},
                        {"name": "family"},
                    ],
                }
            ]
        }
    )
    findings = audit.audit_references(rg, ["sql_template"])
    assert "param_unbound" not in _categories(findings)


def test_f3_unrenderable_reported_when_engine_lacks_jinja2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """把引擎能力声明摘掉 jinja2 后，template_unrenderable 必须重新报出来。

    这条用例的存在同时回答两件事：
    1. 降级路径不是死代码——它有覆盖，改动它测试会红；
    2. 断言不是空洞的（此前写成 `if 支持: assert A else: assert not A`，两条路都过，
       等于没断言）。
    """
    monkeypatch.setattr(audit, "SUPPORTED_TEMPLATE_ENGINES", frozenset({"named"}))
    monkeypatch.setattr(audit, "_JINJA2_SUPPORTED", False)
    rg = make_request_get(
        assets={
            "sql_template": [
                {
                    "id": 1,
                    "code": "sql_jinja",
                    "name": "j",
                    "sql": "select {{ date_col }} from t",
                    "params_schema": [{"name": "date_col"}],
                }
            ]
        }
    )
    findings = audit.audit_references(rg, ["sql_template"])
    hits = [f for f in findings if f["category"] == "template_unrenderable"]
    assert len(hits) == 1
    assert hits[0]["severity"] == "error"
    # 报错文案要把当前声明的引擎列出来，运营才知道为什么
    assert "named" in hits[0]["suggestion"]["next_command"]


def test_f3_plain_named_template_no_engine_finding() -> None:
    rg = make_request_get(
        assets={
            "sql_template": [
                {
                    "id": 1,
                    "code": "sql_named",
                    "name": "n",
                    "sql": "select * from t where dt = :run_date",
                    "params_schema": [{"name": "run_date"}],
                }
            ]
        }
    )
    findings = audit.audit_references(rg, ["sql_template"])
    assert "template_unrenderable" not in _categories(findings)
    assert "template_identifier_param_unsafe" not in _categories(findings)
    assert "param_unbound" not in _categories(findings)


def test_f3_comment_and_cast_not_param() -> None:
    """SQL 注释里的 `:name` 是说明文字，`::DATE` 是类型转换，都不是参数用法。

    Jinja 模板注释里写「`:name` 表达不了这种展开」曾被抽成参数 name 误报 param_unbound。
    """
    jinja_sql = (
        "-- 数组参数会展开成 IN (...)，`:name` 表达不了这种展开\n"
        "select * from t where p in ({% for p in xs %}'{{ p }}'{% endfor %})"
    )
    legacy_sql = "-- 用法示例 :example\nselect dt::DATE from t where dt = :run_date"
    rg = make_request_get(
        assets={
            "sql_template": [
                {"id": 1, "code": "sql_j", "name": "j", "sql": jinja_sql,
                 "params_schema": [{"name": "xs", "type": "array"}]},
                {"id": 2, "code": "sql_l", "name": "l", "sql": legacy_sql,
                 "params_schema": [{"name": "run_date"}]},
            ]
        }
    )
    findings = audit.audit_references(rg, ["sql_template"])
    assert "param_unbound" not in _categories(findings)
    assert "placeholder_unsupported" not in _categories(findings)


def test_f3_legacy_brace_placeholder_unsupported() -> None:
    """legacy 模板（无 Jinja 定界符）里的 `{name}` 平台不替换，取数静默为空，必须报 error。

    现网复刻：`dt = '{data_date}'` 原样进 SQL，模板恒返回 0 行。
    """
    sql = (
        "-- 参数化：{caliber} 只在注释里\n"
        "select * from t where dt = '{data_date}' and sku = '{sku}'"
    )
    rg = make_request_get(
        assets={
            "sql_template": [
                {"id": 1, "code": "sql_brace", "name": "b", "sql": sql,
                 "params_schema": [{"name": "data_date"}, {"name": "sku"}, {"name": "caliber"}]},
            ]
        }
    )
    findings = audit.audit_references(rg, ["sql_template"])
    hits = [f for f in findings if f["category"] == "placeholder_unsupported"]
    assert len(hits) == 1
    assert hits[0]["severity"] == "error"
    assert hits[0]["evidence"][0]["unsupported_placeholders"] == ["data_date", "sku"]
    # `{name}` 不再算"正文里出现"：三个声明都没被真正使用
    unbound = [f for f in findings if f["category"] == "param_unbound"]
    assert unbound[0]["evidence"][0]["in_schema_not_in_text"] == ["caliber", "data_date", "sku"]


def test_f3_method_fstring_script_not_param_unbound() -> None:
    """线上误报复刻：script_example 里的 {y} 是 Python f-string 插值，不是占位符。

    真实资产 mth_quasi_experiment_designs / mth_causal_identification_checklist 的
    params_schema 都是 []（正确状态），旧版扫描器却报它们缺 y/treat/subgroup 等参数。
    """
    rg = make_request_get(
        assets={
            "method": [
                {
                    "id": 1,
                    "code": "mth_quasi",
                    "name": "准实验设计",
                    "description": "设计选型清单",
                    "script_example": (
                        'rhs = f"{treat} + {post} + {treat}:{post}"\n'
                        'm = smf.ols(f"{y} ~ {rhs}", data=df).fit()\n'
                        'return {"att": m.params[key], "se": m.bse[key]}\n'
                    ),
                    "params_schema": [],
                }
            ]
        }
    )
    findings = audit.audit_references(rg, ["method"])
    assert "param_unbound" not in _categories(findings)


def test_f3_method_statsmodels_params_attr_not_param_unbound() -> None:
    """`m.params["_D"]` 是 statsmodels 拟合结果的系数 Series，不是注入的参数字典。

    现网两个方法脚本里所有 `params` 都是这种属性访问形式——提取器的负向后顾必须挡住
    `.params`，否则会把 _D / _tD 当成"正文用到但未声明的参数"报出来。
    """
    rg = make_request_get(
        assets={
            "method": [
                {
                    "id": 1,
                    "code": "mth_its",
                    "name": "中断时间序列",
                    "description": "ITS",
                    "script_example": (
                        'm = smf.ols("y ~ _t + _D + _tD", data=d).fit()\n'
                        'for name in m.params.index:\n'
                        '    rows.append({"coef": m.params[name]})\n'
                        'return {"level_change": m.params["_D"]}\n'
                    ),
                    "params_schema": [],
                }
            ]
        }
    )
    findings = audit.audit_references(rg, ["method"])
    assert "param_unbound" not in _categories(findings)


def test_f3_method_dict_literal_and_slice_not_param_unbound() -> None:
    """守 :name 分支的新误报面：Python 字典字面量与切片不是占位符。"""
    rg = make_request_get(
        assets={
            "method": [
                {
                    "id": 1,
                    "code": "mth_misc",
                    "name": "杂项",
                    "description": "d",
                    "script_example": (
                        "cfg = {'mode': mode}\n"
                        "s = seq[i:j]\n"
                        "x = params\n"  # 有裸 params 词，确保守卫不是靠"没提到 params"跳过
                    ),
                    "params_schema": [],
                }
            ]
        }
    )
    findings = audit.audit_references(rg, ["method"])
    assert "param_unbound" not in _categories(findings)


def test_f3_method_reads_undeclared_param_still_reported() -> None:
    """对照组：脚本真读了未声明的参数就必须报——否则这个检查等于删了。

    后果是实打实的：客户端 invoker 会以 ERR_PARAMS_UNKNOWN 拒掉未声明的入参，
    脚本随后必然 KeyError。
    """
    rg = make_request_get(
        assets={
            "method": [
                {
                    "id": 1,
                    "code": "mth_reads",
                    "name": "读参数",
                    "description": "d",
                    "script_example": 'df = load(params["region"])\n',
                    "params_schema": [{"name": "term"}],
                }
            ]
        }
    )
    findings = audit.audit_references(rg, ["method"])
    hits = [f for f in findings if f["category"] == "param_unbound"]
    assert len(hits) == 1
    ev = hits[0]["evidence"][0]
    assert ev["in_text_not_in_schema"] == ["region"]
    assert ev["in_schema_not_in_text"] == ["term"]


def test_f3_bare_identifier_param_without_enum_flagged() -> None:
    """标识符位置（无引号）的参数缺 enum → info 级提示；值位置（带引号）不报。"""
    rg = make_request_get(
        assets={
            "sql_template": [
                {
                    "id": 1,
                    "code": "sql_ident",
                    "name": "i",
                    "sql": "select {{ date_col }} from t where dt = '{{ run_date }}'",
                    "params_schema": [{"name": "date_col"}, {"name": "run_date"}],
                }
            ]
        }
    )
    findings = audit.audit_references(rg, ["sql_template"])
    hits = [f for f in findings if f["category"] == "template_identifier_param_unsafe"]
    assert len(hits) == 1
    assert hits[0]["severity"] == "info"
    assert hits[0]["evidence"][0]["identifier_params_without_enum"] == ["date_col"]


def test_f3_loop_source_identifier_param_flagged() -> None:
    """循环变量必须回溯到迭代源：报的是 group_by_cols，不是循环局部量 c。

    不回溯就会漏掉现网最危险的那个参数——它落在 SELECT / GROUP BY / ORDER BY 三处裸位置。
    """
    rg = make_request_get(
        assets={
            "sql_template": [
                {
                    "id": 1,
                    "code": "sql_group",
                    "name": "g",
                    "sql": "select 1 from t group by {% for c in group_by_cols %}{{ c }}{% endfor %}",
                    "params_schema": [{"name": "group_by_cols"}],
                }
            ]
        }
    )
    findings = audit.audit_references(rg, ["sql_template"])
    hits = [f for f in findings if f["category"] == "template_identifier_param_unsafe"]
    assert len(hits) == 1
    assert hits[0]["evidence"][0]["identifier_params_without_enum"] == ["group_by_cols"]


def test_f3_bare_numeric_param_not_identifier() -> None:
    """数值参数在裸位置平台按值输出：不报标识符 info，也不报 error。"""
    rg = make_request_get(
        assets={
            "sql_template": [
                {
                    "id": 1,
                    "code": "sql_interval",
                    "name": "n",
                    "sql": (
                        "select 1 from t where dt >= current_date - interval {{ months }} month"
                        "{% if k %} limit {{ k }}{% endif %}"
                    ),
                    "params_schema": [
                        {"name": "months", "type": "integer"},
                        {"name": "k", "type": "number"},
                    ],
                }
            ]
        }
    )
    cats = _categories(audit.audit_references(rg, ["sql_template"]))
    assert "template_identifier_param_unsafe" not in cats
    assert "template_param_unrenderable" not in cats


def test_f3_unrenderable_bare_params_flagged() -> None:
    """数值参数引号内外混用（R9）、bool 直接输出：报 error。"""
    rg = make_request_get(
        assets={
            "sql_template": [
                {
                    "id": 1,
                    "code": "sql_bad",
                    "name": "b",
                    "sql": "select {{- flag }}, {{ m }} from t where a = '{{ n }}' limit {{ n }}",
                    "params_schema": [
                        {"name": "n", "type": "integer"},
                        {"name": "m", "type": "integer"},
                        {"name": "flag", "type": "boolean"},
                    ],
                }
            ]
        }
    )
    findings = audit.audit_references(rg, ["sql_template"])
    hits = [f for f in findings if f["category"] == "template_param_unrenderable"]
    assert len(hits) == 1
    assert hits[0]["severity"] == "error"
    ev = hits[0]["evidence"][0]
    assert ev["numeric_params_quoted_and_bare"] == ["n"]
    assert ev["non_identifier_type_params"] == {"flag": "boolean"}
    assert "template_identifier_param_unsafe" not in _categories(findings)


def test_f3_identifier_param_with_enum_not_flagged() -> None:
    rg = make_request_get(
        assets={
            "sql_template": [
                {
                    "id": 1,
                    "code": "sql_enum",
                    "name": "e",
                    "sql": "select 1 from t group by {% for c in group_by_cols %}{{ c }}{% endfor %}",
                    "params_schema": [
                        {"name": "group_by_cols", "enum": ["channel_code", "category"]}
                    ],
                }
            ]
        }
    )
    findings = audit.audit_references(rg, ["sql_template"])
    assert "template_identifier_param_unsafe" not in _categories(findings)


def test_f3_jinja_syntax_error_flagged() -> None:
    """语法错与引擎是否上线无关——任何引擎下都渲染不出来。"""
    pytest.importorskip("jinja2")
    rg = make_request_get(
        assets={
            "sql_template": [
                {
                    "id": 1,
                    "code": "sql_broken",
                    "name": "b",
                    "sql": "select 1 {% for x in xs %}{{ x }}",  # 缺 endfor
                    "params_schema": [{"name": "xs"}],
                }
            ]
        }
    )
    findings = audit.audit_references(rg, ["sql_template"])
    hits = [f for f in findings if f["category"] == "template_syntax_error"]
    assert len(hits) == 1 and hits[0]["severity"] == "error"



# --------------------------------------------------------------------------- #
# F4 — first_person 上下文豁免
# --------------------------------------------------------------------------- #
def test_f4_quoted_first_person_exempt() -> None:
    rg = make_request_get(
        assets={
            "method": [
                {
                    "id": 1,
                    "code": "mth_q",
                    "name": "方法卡",
                    "description": "用户显式指定（“我只看自营”）以用户为准；其余按默认口径。",
                }
            ]
        }
    )
    findings = audit.audit_content(rg, ["method"])
    assert not findings


def test_f4_own_system_prompt_first_person_exempt() -> None:
    rg = make_request_get(
        assets={
            "system_prompt": [
                {"id": 1, "code": "ecom-eda-bot__system_prompt", "name": "p", "content": "这类问题，我转过去并切换角色。"}
            ]
        }
    )
    findings = audit.audit_content(rg, ["system_prompt"])
    assert not findings


def test_f4_bare_first_person_still_flagged() -> None:
    rg = make_request_get(
        assets={
            "method": [
                {"id": 1, "code": "mth_b", "name": "方法卡", "description": "我们的口径如下：按月聚合。"}
            ]
        }
    )
    findings = audit.audit_content(rg, ["method"])
    assert any("local_info" in f.get("categories_seen", []) for f in findings)


# --------------------------------------------------------------------------- #
# F5 — duplicate 模板族去样板
# --------------------------------------------------------------------------- #
def _family_def(stage: str) -> str:
    return (
        f"{stage}率 = sum({stage}量) / sum(实际 GMV)。"
        "先聚合分子分母再相除，禁止对行级率做算术平均。口径见 mth_rate_formulas。"
    )


def test_f5_template_family_not_duplicate() -> None:
    rg = make_request_get(
        assets={
            "metric": [
                {"id": 1, "code": "mq_a1", "name": "首课到课率", "definition": _family_def("首课到课")},
                {"id": 2, "code": "mq_a4", "name": "4课到课率", "definition": _family_def("4课到课")},
                {"id": 3, "code": "mq_f1", "name": "首课完课率", "definition": _family_def("首课完课")},
                {"id": 4, "code": "mq_f4", "name": "4课完课率", "definition": _family_def("4课完课")},
            ]
        }
    )
    findings = audit.audit_duplicates(rg, ["metric"], similarity=0.75)
    assert "duplicate" not in _categories(findings)


def test_f5_true_duplicate_still_reported() -> None:
    same = "复购率 = sum(复购量) / sum(实际 GMV)。先聚合再相除，口径见 mth_rate_formulas。"
    rg = make_request_get(
        assets={
            "metric": [
                {"id": 1, "code": "mq_dup_a", "name": "复购率甲", "definition": same},
                {"id": 2, "code": "mq_dup_b", "name": "复购率乙", "definition": same},
            ]
        }
    )
    findings = audit.audit_duplicates(rg, ["metric"], similarity=0.75)
    assert "duplicate" in _categories(findings)


# --------------------------------------------------------------------------- #
# F6 — 重复对白名单：降级而非删除
#
# 白名单的设计要点是"可审计"：命中条目降级为 info/duplicate_allowlisted 并把
# reason/reviewed_by 带进 suggestion，而不是从结果里消失。这样 summary 的 by_category
# 会显式给出被抑制条数，运营能看到"这条是谁在什么时候放行的"。
# --------------------------------------------------------------------------- #
def _dup_pair_request() -> Callable:
    same = "复购率 = sum(复购量) / sum(实际 GMV)。先聚合再相除，口径见 mth_rate_formulas。"
    return make_request_get(
        assets={
            "metric": [
                {"id": 1, "code": "mq_dup_a", "name": "复购率甲", "definition": same},
                {"id": 2, "code": "mq_dup_b", "name": "复购率乙", "definition": same},
            ]
        }
    )


def _write_allowlist(tmp_path: Path, body: str) -> Path:
    f = tmp_path / "allow.yaml"
    f.write_text(body, encoding="utf-8")
    return f


def test_f6_allowlisted_pair_downgraded_to_info(tmp_path: Path) -> None:
    al = _write_allowlist(
        tmp_path,
        """
allowlist:
  - kind: metric
    members: [mq_dup_a, mq_dup_b]
    reason: 刻意共存的两套口径
    reviewed_by: tester
    reviewed_at: 2026-08-28
""",
    )
    findings = audit.audit_duplicates(
        _dup_pair_request(), ["metric"], similarity=0.75, allowlist_path=al
    )
    cats = _categories(findings)
    assert "duplicate" not in cats
    hits = [f for f in findings if f["category"] == "duplicate_allowlisted"]
    assert len(hits) == 1
    assert hits[0]["severity"] == "info"
    # 降级不能丢证据链：理由与复核人必须能追溯
    assert hits[0]["suggestion"]["allowlist_reason"].startswith("刻意共存")
    assert hits[0]["suggestion"]["allowlist_reviewed_by"] == "tester"
    assert hits[0]["evidence"], "evidence 不应被降级过程清空"


def test_f6_allowlist_members_order_insensitive(tmp_path: Path) -> None:
    """成员顺序与 finding 的 code 顺序相反时也要命中（键是 sorted(members)）。"""
    al = _write_allowlist(
        tmp_path,
        """
allowlist:
  - kind: metric
    members: [mq_dup_b, mq_dup_a]
    reason: 顺序颠倒也应命中
""",
    )
    findings = audit.audit_duplicates(
        _dup_pair_request(), ["metric"], similarity=0.75, allowlist_path=al
    )
    assert "duplicate_allowlisted" in _categories(findings)


def test_f6_allowlist_does_not_suppress_other_pairs(tmp_path: Path) -> None:
    """白名单只抑制登记的那一对，别的真重复照报——否则等于把检查关了。"""
    same_a = "指标甲 = sum(x) / sum(y)。口径见 mth_rate_formulas，先聚合再相除。"
    same_b = "指标乙 = sum(p) / sum(q)。另一套完全不同的口径说明，先聚合再相除。"
    rg = make_request_get(
        assets={
            "metric": [
                {"id": 1, "code": "mq_a1", "name": "甲一", "definition": same_a},
                {"id": 2, "code": "mq_a2", "name": "甲二", "definition": same_a},
                {"id": 3, "code": "mq_b1", "name": "乙一", "definition": same_b},
                {"id": 4, "code": "mq_b2", "name": "乙二", "definition": same_b},
            ]
        }
    )
    al = _write_allowlist(
        tmp_path,
        """
allowlist:
  - kind: metric
    members: [mq_a1, mq_a2]
    reason: 只放行甲这一对
""",
    )
    findings = audit.audit_duplicates(rg, ["metric"], similarity=0.75, allowlist_path=al)
    allowed = [f for f in findings if f["category"] == "duplicate_allowlisted"]
    still = [f for f in findings if f["category"] == "duplicate"]
    assert len(allowed) == 1
    assert still, "未登记的重复对必须仍以 duplicate 报出"
    assert "mq_b1" in _finding_codes(still) or "mq_b2" in _finding_codes(still)


def test_f6_expired_allowlist_entry_ignored(tmp_path: Path) -> None:
    """过期条目失效——防止白名单永久化成一张没人复核的免罪符。"""
    al = _write_allowlist(
        tmp_path,
        """
allowlist:
  - kind: metric
    members: [mq_dup_a, mq_dup_b]
    reason: 临时放行
    expires_at: 2020-01-01
""",
    )
    findings = audit.audit_duplicates(
        _dup_pair_request(), ["metric"], similarity=0.75, allowlist_path=al
    )
    assert "duplicate" in _categories(findings)
    assert "duplicate_allowlisted" not in _categories(findings)


def test_f6_no_allowlist_file_is_noop(tmp_path: Path) -> None:
    findings = audit.audit_duplicates(
        _dup_pair_request(), ["metric"], similarity=0.75, allowlist_path=tmp_path / "nope.yaml"
    )
    assert "duplicate" in _categories(findings)


def test_f6_shipped_allowlist_loads_cleanly() -> None:
    """随包分发的白名单必须能被 loader 正常解析（开源版默认是空列表）。

    守的是"文件格式写坏导致 loader 抛错 / 静默失效"；条目的键匹配语义由
    test_f6_allowlist_layer_actually_filters 等用例覆盖。
    """
    shipped = audit.load_duplicate_allowlist(None)
    assert isinstance(shipped, dict)
    for entry in shipped.values():
        assert entry["reason"], "白名单条目必须写理由"


def test_f6_allowlist_layer_actually_filters(tmp_path: Path) -> None:
    """声明了 `layer:` 的条目只能抑制该层的 finding。

    曾经的缺陷：loader 在登记精确键之外还额外登记一个 `layer=None` 的通配键，
    而查表侧本来就做"精确键 → None 键"两级回退——两边都做导致 `layer:` 彻底失效，
    一条 `layer: L3` 的条目会连 L1/L2/L4 的 finding 一起抑制，而运营以为只放行了 L3。
    """
    al = _write_allowlist(
        tmp_path,
        """
allowlist:
  - kind: metric
    members: [mq_dup_a, mq_dup_b]
    layer: L3_manifest_co_occurrence
    reason: 只放行 L3
""",
    )
    loaded = audit.load_duplicate_allowlist(al)
    assert len(loaded) == 1, "一个条目只该登记一个键"

    def _probe(layer: str | None) -> str:
        finding = {
            "kind": "metric",
            "category": "duplicate",
            "code": "mq_dup_a ~ mq_dup_b",
            "evidence": [],
            "suggestion": {"layer": layer} if layer else {},
        }
        return audit._apply_duplicate_allowlist([finding], loaded)[0]["category"]

    assert _probe("L3_manifest_co_occurrence") == "duplicate_allowlisted"
    assert _probe("L2_field_similarity") == "duplicate"
    assert _probe(None) == "duplicate"


def test_f6_allowlist_without_layer_matches_any_layer(tmp_path: Path) -> None:
    """反过来，省略 layer 的条目对任意层都生效（YAML 头注释承诺的语义）。"""
    al = _write_allowlist(
        tmp_path,
        """
allowlist:
  - kind: metric
    members: [mq_dup_a, mq_dup_b]
    reason: 任意层都放行
""",
    )
    loaded = audit.load_duplicate_allowlist(al)
    for layer in ("Lv1_alias", "L3_manifest_co_occurrence", None):
        finding = {
            "kind": "metric",
            "category": "duplicate",
            "code": "mq_dup_a ~ mq_dup_b",
            "evidence": [],
            "suggestion": {"layer": layer} if layer else {},
        }
        assert (
            audit._apply_duplicate_allowlist([finding], loaded)[0]["category"]
            == "duplicate_allowlisted"
        ), layer


# --------------------------------------------------------------------------- #
# 工作流 contract 标准引用键（depends_on_methods / depends_on_metrics）
# --------------------------------------------------------------------------- #
def _wf(contract: dict[str, Any], md: str = "无代码提及") -> dict[str, Any]:
    return {"id": 9, "code": "wf_a", "name": "w", "workflow_md": md, "contract": contract}


def test_contract_ref_counts_as_referenced_for_orphan() -> None:
    rg = make_request_get(assets={
        "method": [{"id": 1, "code": "mth_only_in_contract", "name": "m", "description": "d"}],
        "workflow": [_wf({"depends_on_methods": ["mth_only_in_contract"]})],
    })
    findings = audit.audit_references(rg, ["method", "workflow"], show_orphaned=True)
    assert not any(f["category"] == "orphan" and f["code"] == "mth_only_in_contract" for f in findings)


def test_contract_ref_missing_is_broken_ref() -> None:
    rg = make_request_get(assets={
        "method": [{"id": 1, "code": "mth_ok", "name": "m", "description": "d"}],
        "metric": [],
        "workflow": [_wf({"depends_on_methods": ["mth_ok", "mth_gone"], "depends_on_metrics": ["mq_gone"]})],
    })
    findings = audit.audit_references(rg, ["method", "metric", "workflow"], show_broken=True)
    broken = {f["evidence"][0]["field"]: f["evidence"][0]["missing_codes"]
              for f in findings if f["category"] == "broken_ref"}
    assert broken == {
        "contract.depends_on_methods": ["mth_gone"],
        "contract.depends_on_metrics": ["mq_gone"],
    }


def test_contract_ref_skipped_when_target_kind_not_audited() -> None:
    rg = make_request_get(assets={"workflow": [_wf({"depends_on_methods": ["mth_x"]})]})
    findings = audit.audit_references(rg, ["workflow"], show_broken=True)
    assert "broken_ref" not in _categories(findings)


def test_contract_ref_not_in_pack() -> None:
    manifest = {
        "method_codes": ["mth_in"],
        "metric_codes": [],
        "workflows": [{"id": "wf_a", "contract": {
            "depends_on_methods": ["mth_in", "mth_out"], "depends_on_metrics": ["mq_out"],
        }}],
    }
    rg = make_request_get(role_packs=_released_rp(), manifests={("rp", "v1"): manifest})
    findings = [f for f in audit.audit_references(rg, []) if f["category"] == "contract_ref_not_in_pack"]
    assert len(findings) == 1
    ev = findings[0]["evidence"][0]
    assert ev["contract.depends_on_methods"] == ["mth_out"]
    assert ev["contract.depends_on_metrics"] == ["mq_out"]
