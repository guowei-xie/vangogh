"""用 7 个**真实形态**的 sql_template 跑渲染层的端到端烟测。

fixture 是虚构电商示范模板（``tests/unit/fixtures/sql_templates/``），但刻意保留了
真实业务模板里那些手写小模板测不出来的结构：

1. ``trim_blocks=True`` 吃掉 ``{% endfor %}`` 后的换行，把
   ``GROUP BY category`` / ``ORDER BY category`` 黏成 ``GROUP BY categoryORDER BY category``。
2. ``{% if lst %}`` 的守卫检测（Jinja 的 ``find_all`` 不含自身），多个数组参数
   会集体被误判成"无守卫"从而在默认参数下报 R8。

模板写法变更时同步刷新 fixture——这份测试的意义就是"真实形态的模板 + 当前代码 = 能跑"。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from vangogh.common.asset_validation import validate_asset_payload
from vangogh.common.sql_guard import RoleACL, validate_sql
from vangogh.common.template_render import RenderPolicy, detect_mode, render_sql

_FIXTURES = Path(__file__).parent / "fixtures" / "sql_templates"

# 每个模板的底表（决定 fixture ACL）
_TABLES: dict[str, list[str]] = {
    "sql_ecom_goal_tracking_month": ["dwd_order_detail", "dim_channel", "ads_sales_target"],
    "sql_ecom_goal_tracking_channel_group": [
        "dwd_order_detail",
        "dim_channel",
        "ads_sales_target",
    ],
    "sql_ecom_multidim_explore": ["dwd_order_detail"],
    "sql_ecom_channel_metrics_by_dim": ["dwd_order_detail"],
    "sql_ecom_order_actual": ["dwd_order_detail"],
    "sql_ecom_traffic_conversion": ["ads_traffic_daily", "dim_channel"],
    "sql_ecom_user_repurchase_path": ["dwd_order_detail"],
}

_JINJA_TEMPLATES = [
    "sql_ecom_goal_tracking_month",
    "sql_ecom_goal_tracking_channel_group",
    "sql_ecom_multidim_explore",
    "sql_ecom_channel_metrics_by_dim",
]
_LEGACY_TEMPLATES = [
    "sql_ecom_order_actual",
    "sql_ecom_traffic_conversion",
    "sql_ecom_user_repurchase_path",
]


def _load(code: str) -> tuple[str, list[dict]]:
    sql = (_FIXTURES / f"{code}.sql").read_text(encoding="utf-8")
    schema = json.loads((_FIXTURES / f"{code}.params.json").read_text(encoding="utf-8") or "null")
    return sql, schema or []


def _policy() -> RenderPolicy:
    cols = json.loads((_FIXTURES / "table_columns.json").read_text(encoding="utf-8"))
    universe = {c for names in cols.values() for c in names}
    return RenderPolicy(allowed_identifiers=frozenset(universe))


def _acl(code: str) -> RoleACL:
    return RoleACL(role_code="t", allowed_tables={t: ["*"] for t in _TABLES[code]})


def _default_params(schema: list[dict]) -> dict:
    """只补"必填且无 default"的参数，其余走 schema 默认值——模拟默认调用。"""
    out: dict = {}
    for spec in schema:
        if spec.get("required") and "default" not in spec:
            out[spec["name"]] = "2026-01-01" if spec.get("type") == "string" else []
    return out


@pytest.mark.parametrize("code", _JINJA_TEMPLATES)
def test_jinja_template_renders_and_passes_guard(code: str) -> None:
    """默认参数下渲染成功、无占位符残留、且过 SQL 闸门。

    这类模板在修复前调 run_template_sql 一律 SQL_PARSE_FAILED。
    """
    sql, schema = _load(code)
    assert detect_mode(sql) == "jinja"
    rendered = render_sql(sql, _default_params(schema), schema, _policy(), template_code=code)
    assert "{{" not in rendered and "{%" not in rendered
    guarded = validate_sql(rendered, _acl(code))
    assert set(guarded.tables) <= set(_TABLES[code])


@pytest.mark.parametrize("code", _LEGACY_TEMPLATES)
def test_legacy_template_is_byte_identical(code: str) -> None:
    """纯 legacy 模板（这三个 params_schema 都是空的）必须原文不动。"""
    sql, schema = _load(code)
    assert detect_mode(sql) == "legacy"
    assert schema == []
    assert render_sql(sql, {}, schema, _policy(), template_code=code) == sql


@pytest.mark.parametrize("code", list(_TABLES))
def test_all_real_templates_pass_intake_validation(code: str) -> None:
    """存量形态的内容必须能通过提案入库校验——否则等于把存量资产判成非法。"""
    sql, schema = _load(code)
    validate_asset_payload(
        "sql_template", {"code": code, "name": code, "sql": sql, "params_schema": schema}
    )


def test_multidim_group_by_cols_expansion() -> None:
    """动态多维聚合：数组展开的逗号位置与列顺序。"""
    code = "sql_ecom_multidim_explore"
    sql, schema = _load(code)
    rendered = render_sql(
        sql,
        {
            "start_date": "2026-01-01",
            "end_date": "2026-02-01",
            "group_by_cols": ["category", "platform"],
        },
        schema,
        _policy(),
        template_code=code,
    )
    assert "GROUP BY category, platform" in rendered
    validate_sql(rendered, _acl(code))


def test_goal_tracking_channel_group_expansion() -> None:
    """IN (...) 展开：模板自带引号 + finalize 只转义，两者组合不能双重包裹。

    顺带验证中文值不被破坏（渠道组是 '自营渠道' 这种中文串）。
    """
    code = "sql_ecom_goal_tracking_channel_group"
    sql, schema = _load(code)
    rendered = render_sql(
        sql, {"channel_group_list": ["自营渠道", "分销渠道"]}, schema, _policy(), template_code=code
    )
    assert "IN ('自营渠道', '分销渠道')" in rendered
    assert "''自营渠道''" not in rendered
    validate_sql(rendered, _acl(code))


def test_multidim_identifier_injection_blocked() -> None:
    """最危险的参数：group_by_cols 落 GROUP BY / ORDER BY / SELECT 三处裸位置。"""
    from vangogh.common.errors import VangoghError

    code = "sql_ecom_multidim_explore"
    sql, schema = _load(code)
    with pytest.raises(VangoghError) as ei:
        render_sql(
            sql,
            {
                "start_date": "2026-01-01",
                "end_date": "2026-02-01",
                "group_by_cols": ["category FROM x JOIN ads_sales_target ON 1=1 --"],
            },
            schema,
            _policy(),
            template_code=code,
        )
    assert ei.value.code == "TEMPLATE_PARAM_INVALID"
