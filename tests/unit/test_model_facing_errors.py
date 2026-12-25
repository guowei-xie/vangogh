"""给模型看的报错要指出下一步：可选项清单、正确的工具、参数说明，而不是实现细节。"""
from __future__ import annotations

import pytest

from vangogh.common.errors import (
    ForbiddenTable,
    TemplateNotInRole,
    TemplateParamInvalid,
    fix_by_of,
)
from vangogh.common.sql_guard import RoleACL, validate_sql
from vangogh.common.template_render import RenderPolicy, render_sql

_ACL = RoleACL(role_code="r", allowed_tables={"orders": ["*"], "users": ["*"]}, row_filters={})


def test_forbidden_table_lists_visible_tables_and_stays_model_fixable() -> None:
    with pytest.raises(ForbiddenTable) as ei:
        validate_sql("SELECT 1 FROM ordres", _ACL, default_limit=10, max_rows=10)
    e = ei.value
    assert fix_by_of(e.code) == "model", "表名写错也落这里，模型要能自己改"
    assert e.details["visible_tables"] == ["orders", "users"]
    assert "list_tables" in e.message and "运营授权" in e.message and "不要换角色" in e.message


def test_forbidden_table_list_is_bounded() -> None:
    e = ForbiddenTable("x", "r", [f"t{i:03d}" for i in range(80)])
    assert len(e.details["visible_tables"]) == 50 and e.details["visible_tables_total"] == 80


def test_template_not_in_role_lists_available() -> None:
    e = TemplateNotInRole("sql_x", "r", {"sql_a": "月度总览", "sql_b": ""})
    assert "sql_a（月度总览）" in e.message and "sql_b" in e.message
    assert e.details["available_templates"] == [{"id": "sql_a", "name": "月度总览"}, {"id": "sql_b", "name": ""}]


@pytest.mark.parametrize("sql, kw", [("SHOW TABLES", "SHOW"), ("DESCRIBE orders", "DESCRIBE"),
                                     ("EXPLAIN SELECT 1 FROM orders", "EXPLAIN")])
def test_introspection_points_to_tools(sql, kw) -> None:
    with pytest.raises(Exception) as ei:
        validate_sql(sql, _ACL, default_limit=10, max_rows=10)
    msg = ei.value.message
    assert f"不支持 {kw}" in msg and "list_tables" in msg and "describe_table" in msg
    assert "写入" not in msg


def test_write_statement_message_unchanged() -> None:
    with pytest.raises(Exception) as ei:
        validate_sql("DELETE FROM orders", _ACL, default_limit=10, max_rows=10)
    assert "DELETE 这类写入" in ei.value.message


def test_missing_legacy_param_shows_schema_description() -> None:
    schema = [{"name": "data_date", "type": "string", "required": True, "description": "数据分区日"}]
    with pytest.raises(TemplateParamInvalid) as ei:
        render_sql("SELECT 1 FROM orders WHERE dt = :data_date", {}, schema, RenderPolicy(), template_code="t")
    msg = ei.value.message
    assert "data_date" in msg and "string" in msg and "数据分区日" in msg
    assert "占位符" not in msg
