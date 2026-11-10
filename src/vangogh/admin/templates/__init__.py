"""共享的平台全局资产模板（global agent + 全局 system_prompt）。"""
from __future__ import annotations

from pathlib import Path

_TEMPLATES_DIR = Path(__file__).parent


def load_data_collector_agent_md() -> str:
    """读取 data-collector 模板原文（统一脱敏规则已写死，无占位符）。"""
    return (_TEMPLATES_DIR / "data_collector_agent.md").read_text(encoding="utf-8")


def load_platform_global_system_prompt_md() -> str:
    """读取平台全局 system_prompt 模板原文（对外术语规范等跨角色统一约束）。"""
    return (_TEMPLATES_DIR / "platform_global_system_prompt.md").read_text(
        encoding="utf-8"
    )


__all__ = [
    "load_data_collector_agent_md",
    "load_platform_global_system_prompt_md",
]
