"""验证 0024 加的 description 字段在 manifest 消费端真的会被展开。

只验证消费链路（_build_references / _build_manifest 段），不重复测 ORM 列、不打 DB。
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from vangogh.admin.services import role_pack_svc
from vangogh.admin.schemas import ComposeVersionReq
from vangogh.common.models import (
    MethodDef,
    MetricDef,
    SqlTemplate,
    SystemPromptDef,
    WorkflowDef,
)


def _make_metric(code: str, description: str | None) -> MetricDef:
    m = MetricDef(
        code=code, name="实际下单量", definition="dt 维度下的下单计数",
        unit="人", drilldown_dims=["sku", "channel"],
        description=description, content_hash="x",
    )
    return m


def _make_method(code: str, description: str) -> MethodDef:
    m = MethodDef(
        code=code, name="结构归因", description=description,
        script_example=None, script_recommended_deps=None,
        params_schema=[], content_hash="x",
    )
    return m


def _empty_table_result() -> MagicMock:
    r = MagicMock()
    r.scalars.return_value.all.return_value = []
    return r


async def test_build_references_includes_metric_description() -> None:
    """metrics_md 拼接段必须把 description 渲染进去（消费方：注入 agent system prompt）。"""
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_empty_table_result())
    req = ComposeVersionReq(
        version="2026.06.15.1",
        change_summary="x",
        system_prompt_code="role__system_prompt",
        metric_codes=["m1"],
        method_codes=[],
        sql_template_codes=[],
        workflow_codes=[],
        table_acl=[],
    )
    metric_with_desc = _make_metric("m1", description="当期实际下单的买家数（含退款再购）")
    refs = await role_pack_svc._build_references(
        session, req,
        metrics=[metric_with_desc],
        methods=[],
    )
    assert "当期实际下单的买家数（含退款再购）" in refs["metrics_md"]


async def test_build_references_omits_metric_description_when_empty() -> None:
    """description 为空/None 时不应该输出空行污染 markdown。"""
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_empty_table_result())
    req = ComposeVersionReq(
        version="2026.06.15.1",
        change_summary="x",
        system_prompt_code="role__system_prompt",
        metric_codes=["m1"],
        method_codes=[],
        sql_template_codes=[],
        workflow_codes=[],
        table_acl=[],
    )
    metric_no_desc = _make_metric("m1", description=None)
    refs = await role_pack_svc._build_references(
        session, req,
        metrics=[metric_no_desc],
        methods=[],
    )
    md = refs["metrics_md"]
    # name + 单位行后应直接是 definition，没有空行污染
    assert "实际下单量" in md
    assert "dt 维度下的下单计数" in md
    # description=None 不应出现 "None" 字面值
    assert "None" not in md


async def test_build_manifest_arrays_carry_description(monkeypatch: pytest.MonkeyPatch) -> None:
    """sql_templates / methods / workflows 三类 manifest 数组都要带 description 字段。

    用 monkeypatch 替掉资产加载，只验证组装层的字段映射。"""
    role = MagicMock()
    role.code = "ops_analyst"
    role.name = "运营分析师"
    role.description = "L1 运营分析"
    role.id = 1

    sql_with_desc = SqlTemplate(
        code="sql_ecom_x", name="X 模板", sql="SELECT 1",
        params_schema=[], owner=None,
        description="按 SKU 拉取实际下单量",
        content_hash="x",
    )
    method_with_script = MethodDef(
        code="mth_ecom_x", name="结构归因",
        description="拆解到 SKU × 智配维度",
        script_example="print(1)",
        script_recommended_deps="pandas",
        params_schema=[], content_hash="x",
    )
    workflow_with_desc = WorkflowDef(
        code="wf_ecom_x", name="下单体检", workflow_md="# wf",
        contract={"foo": "bar"},
        description="日级达成 + 趋势诊断",
        content_hash="x",
    )
    system_prompt = SystemPromptDef(
        code="ops_analyst__system_prompt", name="ops sp", content="# sp",
        description=None, content_hash="x",
    )

    async def fake_load_enabled(session, model, codes):
        if model is MetricDef:
            return []
        if model is MethodDef:
            return [method_with_script]
        if model is SqlTemplate:
            return [sql_with_desc]
        if model is SystemPromptDef:
            return [system_prompt]
        if model is WorkflowDef:
            return [workflow_with_desc]
        return []

    async def fake_load_global(session):
        return None

    async def fake_build_references(session, req, *, metrics, methods):
        return {"tables_md": "", "metrics_md": "", "methods_md": ""}

    monkeypatch.setattr(role_pack_svc, "_load_enabled", fake_load_enabled)
    monkeypatch.setattr(role_pack_svc, "_load_global_system_prompt", fake_load_global)
    monkeypatch.setattr(role_pack_svc, "_build_references", fake_build_references)

    req = ComposeVersionReq(
        version="2026.06.15.1",
        change_summary="x",
        system_prompt_code="ops_analyst__system_prompt",
        metric_codes=[],
        method_codes=["mth_ecom_x"],
        sql_template_codes=["sql_ecom_x"],
        workflow_codes=["wf_ecom_x"],
        table_acl=[],
    )
    session = AsyncMock()
    manifest = await role_pack_svc._build_manifest(session, role, req)

    assert manifest["sql_templates"][0]["description"] == "按 SKU 拉取实际下单量"
    assert manifest["methods"][0]["description"] == "拆解到 SKU × 智配维度"
    assert manifest["workflows"][0]["description"] == "日级达成 + 趋势诊断"
