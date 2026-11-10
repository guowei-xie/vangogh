# shellcheck shell=bash
# Shell counterpart of vangogh_mcp_naming.py — keep the two in sync.
#
# 用途：在 bash hook / 探针脚本里识别本插件的 MCP 工具调用。
# 用法：
#   source "<plugin>/scripts/_shared/vangogh_mcp_naming.sh"
#   if grep -qE "$VANGOGH_TOOL_REGEX" "$transcript"; then ...; fi
#
# 命名 schema 说明详见同目录 vangogh_mcp_naming.py。

# 完整正则（ERE）：匹配 ``mcp__[plugin_<name>_]vangogh__<tool>``
VANGOGH_TOOL_REGEX='mcp__(plugin_)?([A-Za-z0-9_-]*_)?vangogh__[a-z_][a-z0-9_]*'

# 数据工具白名单（与 Python DATA_TOOLS 保持一致）
VANGOGH_DATA_TOOLS=(run_query run_template_sql describe_table list_tables)

# 取数子集（与 Python QUERY_TOOLS 保持一致）：描述/列表类元数据探查不算取数。
VANGOGH_QUERY_TOOLS=(run_query run_template_sql)
