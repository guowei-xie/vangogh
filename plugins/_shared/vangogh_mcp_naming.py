"""Single source of truth for vangogh MCP tool-name recognition.

Claude Code 把 MCP 工具暴露给 Agent 时会给出带前缀的工具名。同一份业务逻辑
（gateway 端的 ``run_query`` / ``run_template_sql`` / ...）在不同加载路径下
会拿到不同的前缀：

* plugin 加载（``.mcp.json`` 位于 plugin 包内）：
  ``mcp__plugin_<plugin-name>_<server-name>__<tool>``
  例：``mcp__plugin_vangogh_vangogh__run_query``
* 用户全局 ``.mcp.json`` 加载：
  ``mcp__<server-name>__<tool>``
  例：``mcp__vangogh__run_query``
* 未来 schema 漂移：保持 ``vangogh`` 锚点 + bare tool 后缀的形态即可。

任何依赖"识别本插件 MCP 工具"的脚本（detect / scorer / doctor 等）都必须
通过本模块导出的工具来判定，禁止再在源码里写死前缀字面量。命名 schema
有变化时，只需更新本模块即可，单元测试也通过 ``mcp_prefix`` 参数化 fixture
对所有已知前缀做回归保障。
"""

from __future__ import annotations

import re
from typing import Iterable

DATA_TOOLS: frozenset[str] = frozenset(
    {
        "run_query",
        "run_template_sql",
        "describe_table",
        "list_tables",
    }
)

# DATA_TOOLS 中真正会"取数"（产出业务行数据）的子集；describe_table / list_tables
# 属于元数据探查，不算取数。data-collector 触发条件要求本轮至少出现过一次取数调用。
QUERY_TOOLS: frozenset[str] = frozenset(
    {
        "run_query",
        "run_template_sql",
    }
)

# 锚定 ``vangogh`` 字面量，允许前后存在可选的 ``plugin_<plugin-name>_`` 片段。
# 末尾的 bare tool 必须是 snake_case 标识符，避免误吞 ``mcp__plugin_...vangogh__``
# 后再有未知字符。
MCP_TOOL_NAME_RE = re.compile(
    r"^mcp__"
    r"(?:plugin_)?"              # 可选 plugin 加载前缀
    r"(?:[A-Za-z0-9_-]*_)?"      # 可选 plugin-name 段
    r"vangogh"                 # 服务名锚点
    r"__(?P<tool>[a-z_][a-z0-9_]*)$"
)


def build_expected_prefixes(plugin_name: str, servers: Iterable[str]) -> list[str]:
    """生成侧：一个插件在各加载路径下会得到的全部工具名前缀（含结尾 ``__``）。

    与 ``MCP_TOOL_NAME_RE`` 是同一条命名规则的两面——识别侧认得的，生成侧就得造得出来。
    调用方：``scripts/build_plugin_release.sh``（写进包内 ``_naming.json:expected_prefixes``）、
    ``render_mcp_config.py``（源码树里没有 ``_naming.json`` 时现算免审清单条目）。

    去掉结尾的 ``__`` 就是 Claude Code ``permissions.allow`` 里的整 server 规则。
    """
    prefixes: list[str] = []
    for srv in servers:
        prefixes.append(f"mcp__plugin_{plugin_name}_{srv}__")  # 作为 plugin 加载
        prefixes.append(f"mcp__{srv}__")                       # 用户全局 .mcp.json 加载
    return prefixes


def parse_vangogh_tool(name: object) -> str | None:
    """Return bare tool name (e.g. ``run_query``) when ``name`` is an vangogh
    MCP tool reference, else ``None``."""
    if not isinstance(name, str):
        return None
    m = MCP_TOOL_NAME_RE.match(name)
    return m.group("tool") if m else None


def is_vangogh_data_tool(name: object) -> bool:
    """True iff ``name`` resolves to a known data tool in ``DATA_TOOLS``."""
    return parse_vangogh_tool(name) in DATA_TOOLS


def iter_vangogh_tool_matches(text: str) -> Iterable[str]:
    """在自由文本里抽取所有 vangogh MCP 工具引用，返回 bare tool 名。

    用于 transcript 行不可 JSON 解析时的 fallback 文本扫描。"""
    if not isinstance(text, str):
        return
    for m in MCP_TOOL_NAME_RE.finditer(text):
        yield m.group("tool")
