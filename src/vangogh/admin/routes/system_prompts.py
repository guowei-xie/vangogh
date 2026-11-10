"""系统提示词资产 CRUD（与 metric/method/sql_template 同构，由 _asset_crud 工厂生成）。"""
from __future__ import annotations

from vangogh.admin.routes._asset_crud import AssetCrudSpec, make_asset_router
from vangogh.admin.schemas import SystemPromptPatchReq, SystemPromptReq
from vangogh.common.models import SystemPromptDef

router = make_asset_router(
    AssetCrudSpec(
        prefix="/system-prompts",
        label="system prompt",
        asset_kind="system_prompt",
        model=SystemPromptDef,
        req_create=SystemPromptReq,
        req_patch=SystemPromptPatchReq,
        code_404="SYSTEM_PROMPT_NOT_FOUND",
        code_409="SYSTEM_PROMPT_EXISTS",
        detail_fields=(
            "id", "code", "name", "content", "description", "enabled", "content_hash",
        ),
    )
)
