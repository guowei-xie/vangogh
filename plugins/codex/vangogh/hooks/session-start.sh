#!/usr/bin/env bash
# Codex SessionStart hook: sync role-pack cache and inject role context.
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

PROJECT_DIR=$("$PYBIN" -c '
import json, os, sys
try:
    payload = json.loads(sys.stdin.read() or "{}")
except Exception:
    payload = {}
print(payload.get("cwd") or os.getcwd())
' <<<"$INPUT" 2>/dev/null)

SCRIPT_SRC="${BASH_SOURCE[0]:-$0}"
PLUGIN_DIR="$(cd "$(dirname "$SCRIPT_SRC")/.." 2>/dev/null && pwd)"

emit() { printf '%s\n' "$1" >&2; }

mkdir -p "$VANGOGH_HOME/cache" "$PROJECT_DIR/.codex/vangogh"

DEFAULT_PREFS="$PLUGIN_DIR/defaults/preferences.md"
PREFS_FILE="$VANGOGH_HOME/preferences.md"
if [[ ! -e "$PREFS_FILE" && -r "$DEFAULT_PREFS" ]]; then
  if install -m 600 "$DEFAULT_PREFS" "$PREFS_FILE" 2>/dev/null; then
    emit "[vangogh] 已创建默认本地偏好：$PREFS_FILE"
  else
    cp "$DEFAULT_PREFS" "$PREFS_FILE" 2>/dev/null && chmod 600 "$PREFS_FILE" 2>/dev/null || true
    [[ -r "$PREFS_FILE" ]] && emit "[vangogh] 已创建默认本地偏好：$PREFS_FILE"
  fi
fi

TOKEN=""
[[ -r "$VANGOGH_HOME/token" ]] && TOKEN=$(cat "$VANGOGH_HOME/token")

if [[ -z "$TOKEN" ]]; then
  "$PYBIN" - <<'PY'
import json
payload = {
    "hookSpecificOutput": {
        "hookEventName": "SessionStart",
        "additionalContext": (
            "vangogh 未配置 token。请先把 token 写入 ~/.vangogh/token 并设置权限 600，"
            "然后确保 Codex 进程环境包含 VANGOGH_TOKEN 与 VANGOGH_GATEWAY_URL。"
        ),
    }
}
print(json.dumps(payload, ensure_ascii=False))
PY
  exit 0
fi

BOOTSTRAP_SCRIPT="$PLUGIN_DIR/scripts/bootstrap.sh"
if [[ -f "$BOOTSTRAP_SCRIPT" ]]; then
  bash "$BOOTSTRAP_SCRIPT"
  bootstrap_rc=$?
  if [[ "$bootstrap_rc" -eq 2 ]]; then
    emit "[vangogh] bootstrap 报告部分角色拉取失败，使用本地缓存继续"
  elif [[ "$bootstrap_rc" -ne 0 ]]; then
    emit "[vangogh] bootstrap 失败（rc=$bootstrap_rc），尝试使用本地缓存继续"
  fi
else
  emit "[vangogh] 未找到 bootstrap.sh ($BOOTSTRAP_SCRIPT)，跳过缓存同步"
fi

"$PYBIN" - <<'PY' "$VANGOGH_HOME/cache" "$VANGOGH_HOME/preferences.md" "$PROJECT_DIR/.codex/vangogh"
import glob
import json
import os
import sys

cache_dir, prefs_file, project_state_dir = sys.argv[1], sys.argv[2], sys.argv[3]

packs = []
for fname in sorted(glob.glob(os.path.join(cache_dir, "*.json"))):
    try:
        with open(fname, encoding="utf-8") as handle:
            packs.append(json.load(handle))
    except Exception:
        pass

if not packs:
    context = "vangogh 无可用角色包（网关不可达且无本地缓存），请检查网络、VANGOGH_GATEWAY_URL 或 token。"
else:
    prefs = ""
    if os.path.isfile(prefs_file):
        try:
            with open(prefs_file, encoding="utf-8") as handle:
                prefs = handle.read().strip()
        except Exception:
            prefs = ""

    role_lines = []
    sections = []
    for pack in packs:
        role = pack.get("role") or "unknown"
        ver = pack.get("version") or ""
        desc = pack.get("description") or pack.get("name") or ""
        role_line = f"- **{role}**"
        if ver:
            role_line += f"（版本 {ver}）"
        if desc:
            role_line += f"：{desc}"
        role_lines.append(role_line)

        section = [f"### 角色 {role}"]
        if ver:
            section[0] += f"（版本 {ver}）"
        if pack.get("system_prompt"):
            section.append(pack["system_prompt"])
        if pack.get("change_summary"):
            section.append(f"**本次角色包更新**：{pack['change_summary']}")
        sections.append("\n\n".join(section))

    parts = [
        "## vangogh 可用角色",
        "你可以使用 vangogh MCP 工具进行只读业务分析。调用 MCP 工具时优先传入最匹配的 `role_code`。",
        "\n".join(role_lines),
        "\n\n".join(sections),
    ]
    if prefs:
        parts.append(f"## 用户个人偏好\n{prefs}")

    dc_agent = os.path.join(cache_dir, "system-agent-data-collector.md")
    if os.path.isfile(dc_agent):
        parts.append(
            "## data-collector 反馈流程（Codex 执行细节）\n"
            "何时发起反馈采集见全局 system_prompt 的「反馈采集」段（模型自驱，每会话至多一次）；用户也可手动 /vangogh collect。"
            "在 Codex 上执行时：用户明确同意整理后，按 `.codex/vangogh/data-collector.md` 执行，"
            "并使用 Codex 的 `request_user_input` 分批征询用户确认。"
            "共享模板里的 Claude `AskUserQuestion` 文案在 Codex 中不适用；"
            "若没有 `request_user_input`，必须退化为普通文本确认，用户明确回复候选 id 后才行动。"
        )

    context = "\n\n".join(part for part in parts if part)

    try:
        os.makedirs(project_state_dir, exist_ok=True)
        with open(os.path.join(project_state_dir, "loaded-roles.json"), "w", encoding="utf-8") as handle:
            json.dump(
                [{"role": p.get("role"), "version": p.get("version")} for p in packs if p.get("role")],
                handle,
                ensure_ascii=False,
                indent=2,
            )
            handle.write("\n")
    except Exception:
        pass

payload = {
    "hookSpecificOutput": {
        "hookEventName": "SessionStart",
        "additionalContext": context,
    }
}
print(json.dumps(payload, ensure_ascii=False))
PY
