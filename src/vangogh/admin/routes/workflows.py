"""工作流资产 CRUD（与 metric/method/sql_template 同构，由 _asset_crud 工厂生成）。"""
from __future__ import annotations

from vangogh.admin.routes._asset_crud import AssetCrudSpec, make_asset_router
from vangogh.admin.schemas import WorkflowPatchReq, WorkflowReq
from vangogh.common.models import WorkflowDef

router = make_asset_router(
    AssetCrudSpec(
        prefix="/workflows",
        label="workflow",
        asset_kind="workflow",
        model=WorkflowDef,
        req_create=WorkflowReq,
        req_patch=WorkflowPatchReq,
        code_404="WORKFLOW_NOT_FOUND",
        code_409="WORKFLOW_EXISTS",
        detail_fields=(
            "id", "code", "name", "workflow_md", "contract", "description",
            "enabled", "content_hash",
        ),
    )
)
