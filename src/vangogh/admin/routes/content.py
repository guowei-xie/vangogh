"""内容资产 CRUD：metric / sql_template / method 三类（与 system_prompts/workflows 同构）。

工厂在 ``_asset_crud.py``；本文件只声明每类的 spec 并聚合到一个 router 下，admin/server.py
照旧只 include 一个 content.router。
"""
from __future__ import annotations

from fastapi import APIRouter

from vangogh.admin.routes._asset_crud import AssetCrudSpec, make_asset_router
from vangogh.admin.schemas import (
    MethodDefPatchReq,
    MethodDefReq,
    MetricDefPatchReq,
    MetricDefReq,
    SqlTemplatePatchReq,
    SqlTemplateReq,
)
from vangogh.common.models import MethodDef, MetricDef, SqlTemplate

_SPECS = (
    AssetCrudSpec(
        prefix="/metrics",
        label="指标",
        asset_kind="metric",
        model=MetricDef,
        req_create=MetricDefReq,
        req_patch=MetricDefPatchReq,
        code_404="METRIC_NOT_FOUND",
        code_409="METRIC_EXISTS",
        detail_fields=(
            "id", "code", "name", "definition", "unit", "drilldown_dims",
            "description", "enabled", "content_hash",
        ),
    ),
    AssetCrudSpec(
        prefix="/sql-templates",
        label="SQL 模板",
        asset_kind="sql_template",
        model=SqlTemplate,
        req_create=SqlTemplateReq,
        req_patch=SqlTemplatePatchReq,
        code_404="TPL_NOT_FOUND",
        code_409="TPL_EXISTS",
        detail_fields=(
            "id", "code", "name", "sql", "params_schema", "owner",
            "description", "enabled", "content_hash",
        ),
    ),
    AssetCrudSpec(
        prefix="/methods",
        label="方法",
        asset_kind="method",
        model=MethodDef,
        req_create=MethodDefReq,
        req_patch=MethodDefPatchReq,
        code_404="METHOD_NOT_FOUND",
        code_409="METHOD_EXISTS",
        detail_fields=(
            "id", "code", "name", "description", "script_example",
            "script_recommended_deps", "params_schema", "enabled", "content_hash",
        ),
    ),
)

router = APIRouter(tags=["content"])
for _spec in _SPECS:
    router.include_router(make_asset_router(_spec))
