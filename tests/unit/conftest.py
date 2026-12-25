"""Unit-test fixtures specific to MCP tool name prefix coverage.

Claude Code 在不同加载路径下给本插件的 MCP 工具加上不同前缀；为防止再出现
"测试用旧前缀通过、生产用新前缀失效"的隐藏 bug，所有 detect / scorer 类单测
默认通过本 fixture 参数化跑多种前缀。命名 schema 变化时只需在此追加。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

# 让单测可以直接 import 客户端共享模块（plugins/_shared）。
_REPO_ROOT = Path(__file__).resolve().parents[2]
_SHARED_DIR = _REPO_ROOT / "plugins" / "_shared"
if str(_SHARED_DIR) not in sys.path:
    sys.path.insert(0, str(_SHARED_DIR))


# 已知生产 / 历史 / 未来兼容前缀，每个测试都会跑一遍。
KNOWN_MCP_PREFIXES = (
    # Claude Code plugin 加载 (当前生产)。
    "mcp__plugin_vangogh_vangogh__",
    # 用户全局 .mcp.json 加载 (历史 / 独立配置场景)。
    "mcp__vangogh__",
    # 未来 schema 漂移兼容性回归：plugin name 不等于 server name 的场景。
    "mcp__plugin_anyname_vangogh__",
)


@pytest.fixture(params=KNOWN_MCP_PREFIXES, ids=lambda p: p.rstrip("_").rsplit("__", 1)[-1] or p)
def mcp_prefix(request) -> str:
    """返回一种合法的 vangogh MCP 工具名前缀，例如
    ``mcp__plugin_vangogh_vangogh__``；测试用 ``f"{mcp_prefix}run_query"``
    拼出完整工具名。"""
    return request.param
