"""validate_asset_payload 未知字段拒绝 + 三份字段表 SSOT 一致性。

防的就是历史的 silent drop：payload 多塞字段→校验通过→apply 静默丢弃→
reviewer 拿到 merged ok 但资产没更新。详见个人记忆
vangogh_propose_silent_field_drop.md。
"""
from __future__ import annotations

import pytest

from vangogh.admin.services import change_proposal_svc
from vangogh.common.asset_validation import (
    ASSET_ALLOWED_FIELDS,
    ASSET_FIELD_TYPES,
    ASSET_REQUIRED_FIELDS,
    validate_asset_payload,
)
from vangogh.common.errors import VangoghError

# 每个 kind 的最小合法 payload：required 字段全填、类型对、无未知字段。
_MINIMAL_OK: dict[str, dict[str, object]] = {
    "metric": {"code": "m1", "name": "实际下单量", "definition": "..."},
    "method": {"code": "mth1", "name": "成熟度修正", "description": "desc"},
    "sql_template": {"code": "sql1", "name": "tpl", "sql": "SELECT 1"},
    "system_prompt": {"code": "agent__system_prompt", "name": "p", "content": "x"},
    "workflow": {"code": "wf1", "name": "下单体检", "workflow_md": "# t"},
    "table_doc": {"table_name": "ads_order_x", "description": "事实表"},
    "system_agent": {"name": "agent", "version": "1.0", "content_md": "# m"},
}


@pytest.mark.parametrize("kind", list(_MINIMAL_OK.keys()))
def test_unknown_field_rejected(kind: str) -> None:
    payload = dict(_MINIMAL_OK[kind])
    payload["foo"] = "bar"
    with pytest.raises(VangoghError) as ei:
        validate_asset_payload(kind, payload)
    assert ei.value.code == "CP_PAYLOAD_UNKNOWN_FIELD"
    assert ei.value.http_status == 422
    assert ei.value.details["unknown"] == ["foo"]
    assert ei.value.details["target_kind"] == kind


@pytest.mark.parametrize("kind", list(_MINIMAL_OK.keys()))
def test_minimal_payload_accepted(kind: str) -> None:
    validate_asset_payload(kind, _MINIMAL_OK[kind])


def test_unknown_preempts_missing() -> None:
    # 同时缺 definition + 多塞 foo：unknown 应先于 missing 报，避免误导
    # （让用户先发现自己 typo 的字段，而不是被骗去补一个其实存在的字段）。
    with pytest.raises(VangoghError) as ei:
        validate_asset_payload("metric", {"code": "m", "name": "x", "foo": "bar"})
    assert ei.value.code == "CP_PAYLOAD_UNKNOWN_FIELD"


def test_table_doc_owner_is_no_longer_recognized() -> None:
    # owner 是历史幽灵字段：TablesMeta ORM 无此列，但 ASSET_FIELD_TYPES 曾列着。
    # 删除后 owner 应被 unknown 检查拒绝，避免再次静默丢弃。
    assert "owner" not in ASSET_FIELD_TYPES["table_doc"]
    with pytest.raises(VangoghError) as ei:
        validate_asset_payload(
            "table_doc",
            {"table_name": "ads_x", "description": "d", "owner": "ops"},
        )
    assert ei.value.code == "CP_PAYLOAD_UNKNOWN_FIELD"
    assert ei.value.details["unknown"] == ["owner"]


# 派生而非硬编码：未来 _ASSET_SPEC 新增/移除 kind 时本测试自动跟随。
_ASSET_SPEC_KINDS = tuple(change_proposal_svc._ASSET_SPEC.keys())


@pytest.mark.parametrize("kind", _ASSET_SPEC_KINDS)
def test_asset_spec_fields_within_allowed(kind: str) -> None:
    # SSOT 一致性：admin 写库语义（_ASSET_SPEC required+optional）的 payload 字段集
    # 必须 ⊆ 校验层（ASSET_ALLOWED_FIELDS）。任何一处漂移都会让 silent drop 复发。
    # 注：spec.key_attr 是 ORM 列名（table_doc 是 "name"，payload 端用 "table_name"），
    # 与 payload key 不一一对应，不进入此断言。
    spec = change_proposal_svc._ASSET_SPEC[kind]
    spec_fields = {*spec["required"], *spec["optional"]}
    assert spec_fields <= ASSET_ALLOWED_FIELDS[kind], (
        f"{kind} _ASSET_SPEC 含 ASSET_ALLOWED_FIELDS 外字段: "
        f"{sorted(spec_fields - ASSET_ALLOWED_FIELDS[kind])}"
    )


@pytest.mark.parametrize("kind", _ASSET_SPEC_KINDS)
def test_required_fields_align(kind: str) -> None:
    # required 字段两份表（admin 写库 spec + common 校验表）必须等价。
    spec_required = set(change_proposal_svc._ASSET_SPEC[kind]["required"])
    common_required = set(ASSET_REQUIRED_FIELDS[kind])
    assert spec_required == common_required, (
        f"{kind} required 字段两表漂移：spec={spec_required}, common={common_required}"
    )
