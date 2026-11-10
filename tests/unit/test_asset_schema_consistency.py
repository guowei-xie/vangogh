"""三处资产 schema（ASSET_FIELD_TYPES / _ASSET_SPEC / *Req）一致性断言。

历史教训（个人记忆 vangogh_propose_silent_field_drop.md）：三份字段表手抄一旦漂移，
propose apply 会静默丢弃未声明字段。0024 之后 _ASSET_SPEC 已从 SSOT 派生，本测试再
封堵接口层 *Req 的最后一处手抄。
"""
from __future__ import annotations

import pytest

from vangogh.admin import schemas as admin_schemas
from vangogh.admin.services import change_proposal_svc
from vangogh.common.asset_validation import (
    ASSET_FIELD_TYPES,
    ASSET_REQUIRED_FIELDS,
)

# kind -> 对应的 Pydantic *Req 类。system_agent / table_doc / system_prompt 见各自模型；
# table_doc 走单独的 TableDocReq（payload key 与 ORM 列名不同名）。
_REQ_CLASSES = {
    "metric": admin_schemas.MetricDefReq,
    "method": admin_schemas.MethodDefReq,
    "sql_template": admin_schemas.SqlTemplateReq,
    "system_prompt": admin_schemas.SystemPromptReq,
    "workflow": admin_schemas.WorkflowReq,
}


@pytest.mark.parametrize("kind", list(_REQ_CLASSES.keys()))
def test_req_fields_match_asset_field_types(kind: str) -> None:
    """每个 *Req 的字段集必须等于 ASSET_FIELD_TYPES[kind]。任何漂移即红。"""
    req_fields = set(_REQ_CLASSES[kind].model_fields.keys())
    spec_fields = set(ASSET_FIELD_TYPES[kind].keys())
    assert req_fields == spec_fields, (
        f"{kind} *Req 字段与 ASSET_FIELD_TYPES 漂移："
        f"only_in_req={sorted(req_fields - spec_fields)} "
        f"only_in_types={sorted(spec_fields - req_fields)}"
    )


@pytest.mark.parametrize("kind", list(_REQ_CLASSES.keys()))
def test_asset_spec_required_derived_from_ssot(kind: str) -> None:
    """_ASSET_SPEC.required 必须 == ASSET_REQUIRED_FIELDS[kind]（已由 _build_asset_spec 派生）。"""
    assert (
        change_proposal_svc._ASSET_SPEC[kind]["required"]
        == ASSET_REQUIRED_FIELDS[kind]
    )


@pytest.mark.parametrize("kind", list(_REQ_CLASSES.keys()))
def test_asset_spec_required_plus_optional_covers_payload_fields(kind: str) -> None:
    """spec required+optional 加上 key_field 必须覆盖 ASSET_FIELD_TYPES[kind] 全集。

    确保 _build_asset_spec 派生没有遗漏字段；尤其防止新加字段后 apply 走 setattr 循环时
    被静默跳过。
    """
    spec = change_proposal_svc._ASSET_SPEC[kind]
    derived = set(spec["required"]) | set(spec["optional"])
    payload_keys = set(ASSET_FIELD_TYPES[kind].keys())
    # key_field 从 _ASSET_KIND_META 取，覆盖未来非 "code" 主键的资产（如 table_doc 的 "table_name"）
    derived.add(change_proposal_svc._ASSET_KIND_META[kind]["key_field"])
    assert derived == payload_keys, (
        f"{kind} required+optional+key_field 与 ASSET_FIELD_TYPES 不一致："
        f"missing_in_spec={sorted(payload_keys - derived)} "
        f"extra_in_spec={sorted(derived - payload_keys)}"
    )


def test_description_present_for_four_new_assets() -> None:
    """0024 给 metric / sql_template / system_prompt / workflow 补的 description 字段，
    必须在三处 schema 都出现，且类型为 str（optional）。"""
    for kind in ("metric", "sql_template", "system_prompt", "workflow"):
        assert "description" in ASSET_FIELD_TYPES[kind], f"{kind} ASSET_FIELD_TYPES 缺 description"
        assert (
            "description" in change_proposal_svc._ASSET_SPEC[kind]["optional"]
        ), f"{kind} _ASSET_SPEC.optional 缺 description"
        assert (
            "description" in _REQ_CLASSES[kind].model_fields
        ), f"{kind} {_REQ_CLASSES[kind].__name__} 缺 description"
