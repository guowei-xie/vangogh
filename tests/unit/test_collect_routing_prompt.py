"""采集提示词要区分「个人偏好」和「反馈平台」，拿不准时交给主会话问用户。"""
from __future__ import annotations

from vangogh.admin.templates import (
    load_data_collector_agent_md,
    load_platform_global_system_prompt_md,
)


def test_collector_prompt_has_routing_rule() -> None:
    text = load_data_collector_agent_md()
    assert "## 去向判定" in text
    assert "换一位同角色的同事来问同样的问题" in text
    # 去向判定必须排在任务步骤之前，模型先判去向再定类别
    assert text.index("## 去向判定") < text.index("## 任务")


def test_collector_prompt_defers_ambiguous_items_to_user() -> None:
    text = load_data_collector_agent_md()
    assert "VANGOGH_COLLECT_ASK" in text
    assert "用户回答前不进入 `submit_feedback`、不写偏好" in text
    assert "待你决定：个人偏好 / 反馈平台" in text


def test_collector_prompt_always_tells_user_about_written_preference() -> None:
    text = load_data_collector_agent_md()
    assert "或写了个人偏好，任一发生就必须附这句" in text
    # 旧规则：只写偏好时可以不告知
    assert "可在同一句一并带过" not in text
    assert "本轮零上报则完全不提" not in text


def test_global_prompt_triggers_on_stated_default_and_handles_ask() -> None:
    text = load_platform_global_system_prompt_md()
    assert "明确提出今后的默认要求" in text
    assert "VANGOGH_COLLECT_ASK" in text
    assert "仅在真正上报 ≥1 条后" not in text
