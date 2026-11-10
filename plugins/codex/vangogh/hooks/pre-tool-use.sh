#!/usr/bin/env bash
# Codex PreToolUse hook: protect vangogh local state from accidental writes.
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
INPUT=$(cat 2>/dev/null || true)

VANGOGH_HOOK_INPUT="$INPUT" "$PYBIN" - "$VANGOGH_HOME" "$HOME" <<'PY'
import json
import os
import sys

vangogh_home = os.path.abspath(os.path.expanduser(sys.argv[1]))
home = os.path.abspath(os.path.expanduser(sys.argv[2]))

try:
    payload = json.loads(os.environ.get("VANGOGH_HOOK_INPUT") or "{}")
except Exception:
    payload = {}

tool_name = payload.get("tool_name") or ""
tool_input = payload.get("tool_input") or {}
if not isinstance(tool_input, dict):
    tool_input = {}

command = str(tool_input.get("command") or "")
target = str(
    tool_input.get("file_path")
    or tool_input.get("path")
    or tool_input.get("target_file")
    or ""
)

protected_files = {
    os.path.join(vangogh_home, "preferences.md"),
    os.path.join(home, ".vangogh", "preferences.md"),
    os.path.join(vangogh_home, "token"),
    os.path.join(home, ".vangogh", "token"),
}
protected_dirs = {
    os.path.join(vangogh_home, "cache"),
    os.path.join(home, ".vangogh", "cache"),
}

def norm(path: str) -> str:
    return os.path.abspath(os.path.expanduser(path)) if path else ""

def is_protected_path(path: str) -> bool:
    path = norm(path)
    if not path:
        return False
    if path in protected_files:
        return True
    return any(path == directory or path.startswith(directory + os.sep) for directory in protected_dirs)

def block(reason: str) -> None:
    print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
    raise SystemExit(0)

if tool_name in {"apply_patch", "Edit", "Write", "MultiEdit"} and is_protected_path(target):
    block(f"{target} 受 vangogh 保护，请通过插件命令、安装说明或 data-collector 流程更新。")

if tool_name == "Bash" and command:
    protected_tokens = [
        os.path.join(home, ".vangogh", "preferences.md"),
        os.path.join(home, ".vangogh", "token"),
        os.path.join(home, ".vangogh", "cache"),
        os.path.join(vangogh_home, "preferences.md"),
        os.path.join(vangogh_home, "token"),
        os.path.join(vangogh_home, "cache"),
    ]
    writes = (">", "tee ", "rm ", "rm -", "sed -i", "mv ", "cp ", "install ")
    if any(token in command for token in protected_tokens) and any(op in command for op in writes):
        block("Bash 命令试图写入或删除 vangogh 受保护本地状态。")
PY
