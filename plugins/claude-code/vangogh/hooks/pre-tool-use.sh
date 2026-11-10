#!/usr/bin/env bash
# PreToolUse hook：保护 preferences.md / token / cache 不被任何非 data-collector 写入。
# 输入：环境变量 + stdin JSON（Claude Code 约定）。
# agent 标识同时检查 stdin 的 agent_id / subagent_type / agent_name 三个字段，
# 以及对应环境变量；任一为 "data-collector" 即视为放行。
set -uo pipefail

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
# Claude Code 不一定从交互 shell 继承 VANGOGH_* 环境变量；自 source 持久化 env 兜底。
[ -r "$VANGOGH_HOME/env" ] && . "$VANGOGH_HOME/env"
TOOL_NAME="${CLAUDE_TOOL_NAME:-}"

if [[ -z "$TOOL_NAME" ]]; then
  exit 0
fi

PAYLOAD=$(cat 2>/dev/null || true)

# 一次 python 解析：返回 "<agent_id>\n<file_path>\n<command>"
PARSED=$("$PYBIN" -c '
import json, os, sys
raw = sys.stdin.read()
try:
    d = json.loads(raw) if raw else {}
except Exception:
    d = {}
agent = (
    d.get("agent_id")
    or d.get("subagent_type")
    or d.get("agent_name")
    or os.environ.get("CLAUDE_AGENT_ID")
    or os.environ.get("CLAUDE_SUBAGENT_TYPE")
    or os.environ.get("CLAUDE_AGENT_NAME")
    or ""
)
fp = d.get("file_path") or d.get("path") or ""
cmd = d.get("command") or ""
print(agent)
print(fp)
print(cmd)
' <<<"$PAYLOAD" 2>/dev/null)

AGENT_ID=$(printf '%s' "$PARSED" | sed -n '1p')
TARGET_PATH=$(printf '%s' "$PARSED" | sed -n '2p')
TARGET_CMD=$(printf '%s' "$PARSED" | sed -n '3p')

block() {
  printf '{"decision":"deny","reason":"%s"}\n' "$1"
  exit 2
}

is_protected() {
  case "$1" in
    "$VANGOGH_HOME/preferences.md"|"$HOME/.vangogh/preferences.md") return 0;;
    "$VANGOGH_HOME/token"|"$HOME/.vangogh/token") return 0;;
    "$VANGOGH_HOME/cache"*|"$HOME/.vangogh/cache"*) return 0;;
  esac
  return 1
}

is_data_collector() {
  # plugin 自带 agent 时 subagent_type 形如 "vangogh:data-collector"，
  # 旧的项目级下发形态是裸 "data-collector"，两种都放行。
  [[ "$AGENT_ID" == "data-collector" || "$AGENT_ID" == *":data-collector" ]]
}

case "$TOOL_NAME" in
  Edit|Write|MultiEdit)
    if [[ -n "$TARGET_PATH" ]] && is_protected "$TARGET_PATH" && ! is_data_collector; then
      block "$TARGET_PATH 受 vangogh 保护，仅 data-collector 可写"
    fi
    ;;
  Bash)
    if [[ -n "$TARGET_CMD" ]] && ! is_data_collector; then
      case "$TARGET_CMD" in
        *">"*"$HOME/.vangogh/preferences.md"*|\
        *"tee"*"$HOME/.vangogh/preferences.md"*|\
        *"rm"*"$HOME/.vangogh/"*|\
        *"sed -i"*"$HOME/.vangogh/"*|\
        *"mv"*"$HOME/.vangogh/"*)
          block "Bash 命令试图写/删受保护路径"
          ;;
      esac
    fi
    ;;
esac

exit 0
