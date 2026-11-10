---
description: 写入 vangogh token 到 ~/.vangogh/token
argument-hint: <token>
allowed-tools: Bash
---

将参数 `$ARGUMENTS` 写入 `~/.vangogh/token` 并设置权限 600。如未传参数，提示用户向管理员申请。
写入后会用 `render_mcp_config.py` 把真实网关 URL + 新 token **烘焙**进已安装插件的 `.mcp.json`（CLI / 桌面统一）。
这样即便启动 `claude` 的终端没 `source ~/.vangogh/env`，MCP server 也能连上、且用的是新 token。

```bash
!mkdir -p ~/.vangogh
if [ -z "$ARGUMENTS" ]; then echo "用法：/vangogh token-set <token>。请先向管理员申请。"; exit 0; fi
printf '%s' "$ARGUMENTS" > ~/.vangogh/token
chmod 600 ~/.vangogh/token
echo "token 已写入 ~/.vangogh/token（仅本机可读）。"

PLUGIN_DIR="${CLAUDE_PLUGIN_ROOT:-$HOME/.vangogh/plugin}"
MCP_JSON="$PLUGIN_DIR/.mcp.json"
RENDER="$PLUGIN_DIR/scripts/render_mcp_config.py"
# 无条件烘焙：把真实网关 URL + token 写进已安装插件的 .mcp.json（CLI / 桌面统一），
# 不再依赖启动终端是否 source 了 ~/.vangogh/env。
# render_mcp_config 按「命令行 > 环境变量 > ~/.vangogh/env 文件」解析网关地址，故无需本壳带 env。
if [ -r "$RENDER" ]; then
  if python3 "$RENDER" --target plugin --plugin-dir "$PLUGIN_DIR" --token-file ~/.vangogh/token >/dev/null 2>&1; then
    echo "已把网关地址 + token 烘焙进 MCP 配置（$MCP_JSON）。请完全重启 Claude Code / 桌面 App 生效。"
  else
    echo "提示：自动烘焙 MCP 配置失败（多半是网关地址未知）；可先 source ~/.vangogh/env 再重跑 /vangogh:token-set，或运行 /vangogh:doctor --fix。请重启会话。"
  fi
else
  echo "未找到 render_mcp_config.py；请重启会话/桌面 App 生效。"
fi
```
