"""submit_feedback 服务端校验（PR-1.3）。

只覆盖 _validate_feedback_candidates 与 _validate_session_context 纯函数逻辑，不接 DB。
"""
from __future__ import annotations

import pytest

from vangogh.common.errors import VangoghError
from vangogh.gateway.mcp_handlers import (
    _EXPECTED_OUTCOME_MAX_LEN,
    _SESSION_SCENARIO_MAX_LEN,
    SubmitFeedbackReq,
    _validate_feedback_candidates,
    _validate_session_context,
)


def _req(**overrides) -> SubmitFeedbackReq:
    base = {
        "role_code": "ecom_ops_analyst",
        "batch_id": "b1",
        "session_scenario": "用户在分析转化漏斗，缺少按渠道维度的指标。",
        "expected_outcome": "沉淀按渠道复购率 metric；验证：同问题一次返回。",
    }
    base.update(overrides)
    return SubmitFeedbackReq(**base)


def _candidate(**overrides):
    base = {
        "id": "C1",
        "category": "sql_template",
        "target_kind": "sql_template",
        "target_code": "channel_retention_sql",
        "summary": "新增按渠道复购率模板",
        "diff_or_new": "+ SELECT 1\n",
        "asset_payload": {
            "code": "channel_retention_sql",
            "name": "按渠道复购率",
            "sql": "SELECT 1",
            "params_schema": [],
            "owner": "data",
        },
    }
    base.update(overrides)
    if base["category"] != base.get("target_kind"):
        base.setdefault("target_kind", base["category"])
    return base


def test_empty_candidates_rejected():
    with pytest.raises(VangoghError) as exc:
        _validate_feedback_candidates([])
    assert exc.value.code == "FEEDBACK_EMPTY"


def test_too_many_candidates_rejected():
    cs = [_candidate(id=f"C{i}") for i in range(6)]
    with pytest.raises(VangoghError) as exc:
        _validate_feedback_candidates(cs)
    assert exc.value.code == "FEEDBACK_TOO_MANY"


def test_missing_required_field_rejected():
    bad = _candidate()
    bad.pop("summary")
    with pytest.raises(VangoghError) as exc:
        _validate_feedback_candidates([bad])
    assert exc.value.code == "FEEDBACK_MISSING_FIELD"
    assert "summary" in exc.value.details["missing"]


def test_preference_category_rejected():
    bad = _candidate(category="preference", target_kind="preference")
    with pytest.raises(VangoghError) as exc:
        _validate_feedback_candidates([bad])
    assert exc.value.code == "FEEDBACK_PREFERENCE_LEAKED"


def test_unknown_category_rejected():
    bad = _candidate(category="random_category", target_kind="random_category")
    with pytest.raises(VangoghError) as exc:
        _validate_feedback_candidates([bad])
    assert exc.value.code == "FEEDBACK_BAD_CATEGORY"


def test_duplicate_id_rejected():
    a = _candidate(id="C1")
    b = _candidate(id="C1", summary="another")
    with pytest.raises(VangoghError) as exc:
        _validate_feedback_candidates([a, b])
    assert exc.value.code == "FEEDBACK_DUP_ID"


def test_lightweight_candidates_pass_without_target_or_asset_payload():
    cs = [
        {
            "id": "C1",
            "category": "method",
            "target_file": "references/methods.md",
            "summary": "补充有效统计周期判断规则",
            "diff_or_new": "不能简单取 MAX(month)，需要结合复购窗口判断。",
        },
        {
            "id": "C2",
            "category": "sql_template",
            "target_file": "references/sql_templates.md",
            "summary": "修正追标 SQL 分组字段",
            "diff_or_new": "GROUP BY 应按 l.order_month，而不是 l.pay_month。",
        },
        {
            "id": "C3",
            "category": "metric",
            "summary": "补充复购率指标说明",
            "diff_or_new": "复购率分母需要明确为下单量。",
        },
        {
            "id": "C4",
            "category": "table_doc",
            "summary": "修正表字段说明",
            "diff_or_new": "promo_start_date 表示大促窗口开始日期。",
        },
    ]
    _validate_feedback_candidates(cs)


def test_target_kind_must_match_category_when_present():
    bad = {
        "id": "C1",
        "category": "method",
        "target_kind": "metric",
        "summary": "补充方法",
        "diff_or_new": "raw",
    }
    with pytest.raises(VangoghError) as exc:
        _validate_feedback_candidates([bad])
    assert exc.value.code == "FEEDBACK_BAD_TARGET_KIND"


def test_structured_asset_payload_still_validated_when_present():
    bad = {
        "id": "C1",
        "category": "method",
        "target_kind": "method",
        "summary": "补充方法",
        "diff_or_new": "raw",
        "asset_payload": {"code": "repurchase_method", "name": "复购方法"},
    }
    with pytest.raises(VangoghError) as exc:
        _validate_feedback_candidates([bad])
    assert exc.value.code == "FEEDBACK_BAD_ASSET_PAYLOAD"
    assert "description" in exc.value.details["missing"]


def test_valid_batch_passes():
    cs = [
        _candidate(id="C1", category="sql_template"),
        _candidate(
            id="C2",
            category="metric",
            target_kind="metric",
            target_code="retention_rate",
            asset_payload=None,
        ),
        _candidate(
            id="C3",
            category="method",
            target_kind="method",
            target_code="retention_analysis",
            asset_payload={
                "code": "retention_analysis",
                "name": "复购分析",
                "description": "分析转化漏斗",
            },
        ),
        _candidate(
            id="C4",
            category="table_doc",
            target_kind="table_doc",
            target_code="dwd_order",
            asset_payload=None,
        ),
    ]
    _validate_feedback_candidates(cs)  # 不抛即通过


def test_skill_category_rejected():
    """skill 类目已下线，显式拒绝（不再当作合法白名单）。"""
    bad = _candidate(category="skill")
    with pytest.raises(VangoghError) as exc:
        _validate_feedback_candidates([bad])
    assert exc.value.code == "FEEDBACK_BAD_CATEGORY"


def test_non_dict_candidate_rejected():
    with pytest.raises(VangoghError) as exc:
        _validate_feedback_candidates(["not a dict"])  # type: ignore[arg-type]
    assert exc.value.code == "FEEDBACK_BAD_SHAPE"


# ---------- _validate_session_context ----------


def test_session_context_happy_path_trims():
    scenario, outcome = _validate_session_context(
        _req(session_scenario="  目标与现状  ", expected_outcome="  期望与验收  ")
    )
    assert scenario == "目标与现状"
    assert outcome == "期望与验收"


@pytest.mark.parametrize("value", [None, "", "   ", "\n\t"])
def test_session_scenario_required(value):
    with pytest.raises(VangoghError) as exc:
        _validate_session_context(_req(session_scenario=value))
    assert exc.value.code == "FEEDBACK_MISSING_SCENARIO"


def test_session_scenario_length_capped():
    with pytest.raises(VangoghError) as exc:
        _validate_session_context(_req(session_scenario="x" * (_SESSION_SCENARIO_MAX_LEN + 1)))
    assert exc.value.code == "FEEDBACK_SCENARIO_TOO_LONG"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_expected_outcome_required(value):
    with pytest.raises(VangoghError) as exc:
        _validate_session_context(_req(expected_outcome=value))
    assert exc.value.code == "FEEDBACK_MISSING_OUTCOME"


def test_expected_outcome_length_capped():
    with pytest.raises(VangoghError) as exc:
        _validate_session_context(_req(expected_outcome="y" * (_EXPECTED_OUTCOME_MAX_LEN + 1)))
    assert exc.value.code == "FEEDBACK_OUTCOME_TOO_LONG"


@pytest.mark.parametrize("field", ["summary", "diff_or_new"])
def test_non_text_field_rejected(field):
    with pytest.raises(VangoghError) as exc:
        _validate_feedback_candidates([_candidate(**{field: {"sql": "SELECT 1"}})])
    assert exc.value.code == "FEEDBACK_BAD_SHAPE"
    assert exc.value.details["fields"] == [field]
