"""Single source of truth for vangogh MCP tool-name recognition.

Claude Code 把 MCP 工具暴露给 Agent 时会给出带前缀的工具名。同一份业务逻辑
（gateway 端的 ``run_query`` / ``run_template_sql`` / ...）在不同加载路径下
会拿到不同的前缀：

* plugin 加载（``.mcp.json`` 位于 plugin 包内）：
  ``mcp__plugin_<plugin-name>_<server-name>__<tool>``
  例：``mcp__plugin_vangogh_vangogh__run_query``
* 用户级 / 项目级登记（``claude mcp add`` 写进 ``~/.claude.json``，或项目根的
  ``.mcp.json``）：``mcp__<server-name>__<tool>``
  例：``mcp__vangogh__run_query``
* 未来 schema 漂移：保持 ``vangogh`` 锚点 + bare tool 后缀的形态即可。

生成侧 ``build_expected_prefixes`` 与识别正则 ``MCP_TOOL_NAME_RE`` 是同一条命名规则的
两面，由 tests/unit/test_render_mcp_config.py 互相回归。命名 schema 有变化时只改本模块，
禁止在别处写死前缀字面量。

（原识别侧工具函数与 vangogh_mcp_naming.sh 只服务于 codex 端的 detect / scorer，
2026-11-30 随 codex 端移除；需要时从 git 历史取回。）
"""

from __future__ import annotations

import re
from typing import Iterable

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
