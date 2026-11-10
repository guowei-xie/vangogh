---
description: 显式触发 vangogh data-collector 反馈收集流程（与模型自驱采集等价）
argument-hint: (无参数)
allowed-tools: Bash
---

校验前置条件，让 Claude 立即按 data-collector subagent 的指令完成一轮反馈采集。反馈采集已改为模型自驱（in-band，每会话至多一次）；本命令是同一套流程的显式手动入口，无时间节流。

```bash
!set +e
# Windows 编码兼容层（mac/linux no-op）。__VANGOGH_COMPAT_LOADED 是注入标记，勿删。
__VANGOGH_COMPAT_LOADED=1
__VANGOGH_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd 2>/dev/null || pwd)"
for _wc in "$__VANGOGH_DIR/_shared/windows_compat.sh" \
           "$__VANGOGH_DIR/../scripts/_shared/windows_compat.sh" \
           "$__VANGOGH_DIR/../../../_shared/windows_compat.sh" \
           "$__VANGOGH_DIR/../../../../plugins/_shared/windows_compat.sh"; do
  [ -r "$_wc" ] && . "$_wc" && break
done
if command -v vangogh_detect_python >/dev/null 2>&1; then
  PYBIN=$(vangogh_detect_python) || { printf '%s\n' "[FAIL] 未找到可用 Python 解释器" >&2; exit 1; }
  vangogh_python_env
else
  PYBIN="python3"
fi

VANGOGH_HOME="${VANGOGH_HOME:-$HOME/.vangogh}"
PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$(pwd)}"
# 优先用 Claude Code 注入的 CLAUDE_PLUGIN_ROOT；slash command 子 shell 没拿到时
# 退到 VANGOGH_PLUGIN_DIR / 默认安装路径，避免 [FAIL] data-collector subagent 未下发。
PLUGIN_DIR="${CLAUDE_PLUGIN_ROOT:-${VANGOGH_PLUGIN_DIR:-$HOME/.vangogh/plugin}}"

"$PYBIN" - "$VANGOGH_HOME" "$PROJECT_DIR" "$PLUGIN_DIR" <<'PY'
import os
import sys

vangogh_home, project_dir, plugin_dir = sys.argv[1], sys.argv[2], sys.argv[3]

token_path = os.path.join(vangogh_home, "token")
if not os.path.isfile(token_path) or not open(token_path, errors="ignore").read().strip():
    print("[FAIL] token 未配置。请先运行 /vangogh token-set <token>，然后重启 Claude Code 会话。")
    sys.exit(0)

if not os.environ.get("VANGOGH_GATEWAY_URL"):
    print("[FAIL] VANGOGH_GATEWAY_URL 未设置。请先 source ~/.vangogh/env 并重启 Claude Code 会话，然后运行 /vangogh doctor。")
    sys.exit(0)

# data-collector 现在以 plugin 自带 agent（vangogh:data-collector）形态注册；
# 文件路径在 plugin 包内 agents/data-collector.md，session-start 可覆盖为网关最新版本。
agent_path = ""
if plugin_dir:
    agent_path = os.path.join(plugin_dir, "agents", "data-collector.md")
if not agent_path or not os.path.isfile(agent_path) or not os.access(agent_path, os.R_OK):
    print("[FAIL] data-collector subagent 未下发：" + (agent_path or "<plugin_dir 未设置>"))
    print("修复：重启 Claude Code 会话以触发 SessionStart hook；若仍失败，运行 /vangogh doctor。")
    sys.exit(0)

print("=== vangogh collect ===")
print("状态: READY")
print("说明: 显式手动触发；反馈采集已无时间节流，其它前置条件保持不变。")
print("data-collector subagent: " + agent_path)
print("上下文: data-collector 会强制生成 session_scenario（为什么提）与 expected_outcome（怎样算解决）；如本轮无明确分析意图请直接退出本流程。")
PY
```

如果上方状态为 `[FAIL]`，停止任务并把失败原因与修复命令反馈给用户。

如果上方状态为 `READY`，请按以下顺序执行：

1. **严格自检本次会话的工具调用历史**：当且仅当本会话至少成功调用过一次 vangogh MCP 工具时，才继续往下走。工具名前缀以 plugin 包内 `_naming.json:expected_prefixes` 为准（典型形态如 `mcp__plugin_vangogh_vangogh__*` 或 `mcp__vangogh__*`），不要凭记忆拼前缀。否则**按以下分层中止**，不要进入 data-collector 流程：

   - **场景 A**：本会话**完全没看到任何 vangogh 调用**（既无符合 `_naming.json:expected_prefixes` 的 MCP 工具调用，也无对 `VANGOGH_GATEWAY_URL/mcp/v1/` 的 Bash/curl 直连）：
     告知用户「本会话尚未通过 vangogh MCP 取数，data-collector 没有素材可提炼，已中止」。
   - **场景 B**：transcript 里**看到了对 `VANGOGH_GATEWAY_URL/mcp/v1/` 的 Bash/curl 直连**但**没有任何符合 `_naming.json:expected_prefixes` 的 MCP 工具调用**：
     这通常意味着 **MCP server 未在 Claude Code 里注册**或**实际工具名前缀与预期漂移**，data-collector 没有可识别的取数素材。
     告知用户：「检测到 HTTP 直连网关调用但未识别到任何匹配预期前缀的 MCP 工具——可能是 MCP 协议层未就绪，也可能是命名 schema 漂移。请先运行 `/vangogh:doctor`，查看「MCP 协议层探针」和「前缀漂移探针」；修好后再重试采集。本次 collect 已中止。」

2. 满足条件时，立即用 Agent 工具调用子代理（`subagent_type: "vangogh:data-collector"`，文件位于 `${CLAUDE_PLUGIN_ROOT}/agents/data-collector.md`），**并在发起 prompt 中显式指定 `interactive` 模式**（用户主动触发即代表想参与，走逐条勾选，不走后台静默的 `silent` 模式）。这是用户显式触发，**不要再追问**是否启动；但 data-collector `interactive` 模式的「候选变更默认全不勾选、勾选后才提交」红线必须严格遵守。
