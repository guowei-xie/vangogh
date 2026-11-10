"""服务端参数校验与客户端 invoker 的一致性守护。

``plugins/_shared/vangogh_run_method.py`` 是**下发到用户机器独立运行**的脚本——没有
``vangogh`` 包可以 import，所以服务端不能复用它的代码，只能各写一份。交付形态
强制了这份重复，那就用测试把它钉住。

漂移会怎么伤人：同一个 ``params_schema`` 在 method（客户端校验）与 sql_template
（服务端校验）两条路上表现不一致。运营在后台写 ``type: "str"``，method 那边收，
template 这边拒——而两处用的是同一份词汇表、同一个后台表单。
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from vangogh.common.template_render import TYPE_MAP

REPO_ROOT = Path(__file__).resolve().parents[2]
INVOKER = REPO_ROOT / "plugins" / "_shared" / "vangogh_run_method.py"


def _invoker():
    spec = importlib.util.spec_from_file_location("vangogh_run_method_parity", INVOKER)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_type_map_keys_identical() -> None:
    """词汇表必须逐键一致——别名（str/int/bool/list/dict）也算。"""
    assert set(TYPE_MAP) == set(_invoker()._TYPE_MAP)


def test_type_map_values_identical() -> None:
    plugin_map = _invoker()._TYPE_MAP
    assert {k: tuple(v) for k, v in TYPE_MAP.items()} == {
        k: tuple(v) for k, v in plugin_map.items()
    }


def test_bool_is_excluded_from_numeric_types() -> None:
    """两侧都必须把 bool 排除在 int/number 之外。

    Python 里 ``True`` 是 ``int`` 的实例——不显式排除的话 ``{"n": True}`` 会静默通过
    ``type: integer`` 校验，然后在 SQL 里渲染成 ``'True'``。
    """
    for label in ("int", "integer", "number", "float"):
        assert bool not in TYPE_MAP[label], label
    for label in ("bool", "boolean"):
        assert TYPE_MAP[label] == (bool,), label


def test_validation_order_matches_unknown_before_missing() -> None:
    """校验顺序：未声明的 key 先于必填缺失。

    顺序有意义：typo 出来的 key 应该被点名，而不是被"缺必填"的报错掩盖。
    """
    from vangogh.common.errors import VangoghError
    from vangogh.common.template_render import RenderPolicy, TemplatePlan, resolve_params

    plan = TemplatePlan(
        mode="jinja",
        value_params=frozenset({"a"}),
        declared={"a": {"name": "a", "type": "string", "required": True}},
    )
    try:
        # 同时犯两个错：多传 typo、少传必填 a
        resolve_params({"typo": 1}, plan, RenderPolicy(), template_code="tpl")
    except VangoghError as exc:
        assert "typo" in exc.message, f"应先报未声明的 key，实际：{exc.message}"
    else:  # pragma: no cover
        raise AssertionError("应当抛错")


# ---------------------------------------------------------------------------
# 审计扫描器 vs 平台渲染层：标识符位置判定必须一致
# ---------------------------------------------------------------------------
# `skills/vangogh-operate/scripts/audit.py` 随 skill 独立分发、不能 import
# vangogh，所以它对"哪些参数落标识符位置"另写了一份判据（正则看 `{{` 前一个字符），
# 而平台看的是 Jinja AST 里同一个 Output 节点内的 TemplateData 兄弟。
#
# 这份重复是交付形态强制的，但它复制的是**安全判定**——分叉的后果不是漏报，是误导
# 运营：审计说"给这几个参数补 enum"，而渲染器认定的标识符参数是另一批，运营补完
# 该收窄的没收窄。所以拿 7 个真实形态的示范模板当语料把两边钉在一起。

_FIXTURES = REPO_ROOT / "tests" / "unit" / "fixtures" / "sql_templates"


def _audit_module():
    spec = importlib.util.spec_from_file_location(
        "audit_parity",
        REPO_ROOT / "skills" / "vangogh-operate" / "scripts" / "audit.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _audit_bare_params(audit, sql: str, schema: list[dict]) -> set[str]:
    return audit._classify_bare_params(sql, audit._schema_specs(schema))[0]


@pytest.mark.parametrize(
    "code",
    [
        "sql_ecom_goal_tracking_month",
        "sql_ecom_goal_tracking_channel_group",
        "sql_ecom_multidim_explore",
        "sql_ecom_channel_metrics_by_dim",
    ],
)
def test_audit_and_platform_agree_on_identifier_params(code: str) -> None:
    from vangogh.common.template_render import lint_template

    audit = _audit_module()
    sql = (_FIXTURES / f"{code}.sql").read_text(encoding="utf-8")
    schema = json.loads((_FIXTURES / f"{code}.params.json").read_text(encoding="utf-8") or "null")

    platform = lint_template(sql, schema or [], template_code=code).identifier_params
    scanner = _audit_bare_params(audit, sql, schema or [])
    assert scanner == set(platform), (
        f"{code}: 扫描器判定 {sorted(scanner)}，渲染层判定 {sorted(platform)}。"
        "两者分叉会让运营补错 enum。"
    )


# 裸数值位置：平台按 AST 判引号内外，审计按原文前后字符判，两边要一致
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM t WHERE dt >= CURRENT_DATE - INTERVAL {{ n }} MONTH",
        "SELECT ({{ n }}), a,{{ n }},b FROM t LIMIT {{ n }}",
        "SELECT * FROM t{% if n %} LIMIT {{- n }}{% endif %}",
        "SELECT {{ c }} FROM t WHERE x = '{{ n }}'",
        "SELECT {{ c }} FROM t WHERE x = '{{ n }}' LIMIT {{ n }}",
        "SELECT {{- c }}, {{ flag }} FROM t",
    ],
)
def test_audit_and_platform_agree_on_bare_numeric(sql: str) -> None:
    from vangogh.common.errors import VangoghError
    from vangogh.common.template_render import lint_template

    audit = _audit_module()
    schema = [
        {"name": "n", "type": "integer"},
        {"name": "c", "type": "string"},
        {"name": "flag", "type": "boolean"},
    ]
    bare, mixed, bad_type = audit._classify_bare_params(sql, audit._schema_specs(schema))
    try:
        plan = lint_template(sql, schema, template_code="tpl")
    except VangoghError as exc:
        assert (exc.details or {}).get("rule") == "R9"
        assert mixed == {"n"}
    else:
        assert not mixed
        # bool 等非标识符类型平台归入标识符位置、渲染期才拒；审计提前单列为 error
        assert bare == set(plan.identifier_params) - set(bad_type)


def test_audit_numeric_types_match_platform() -> None:
    from vangogh.common.template_render import _NUMERIC_TYPES

    audit = _audit_module()
    assert audit._NUMERIC_PARAM_TYPES == _NUMERIC_TYPES
    assert audit._NON_IDENT_PARAM_TYPES == {
        k for k, v in TYPE_MAP.items() if set(v) & {bool, list, dict}
    }
