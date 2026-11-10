---
description: 显式触发 vangogh data-collector 反馈收集流程（仅绕过时间节流）
argument-hint: (无参数)
---

校验前置条件与本会话素材证据，并刷新 data-collector 时间节流戳，让 Codex 立即读取并按 data-collector 指令完成一轮反馈采集。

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

SCRIPT_SRC="${BASH_SOURCE[0]:-$0}"
if [ -n "${VANGOGH_PLUGIN_DIR:-}" ]; then
  PLUGIN_DIR_GUESS="$VANGOGH_PLUGIN_DIR"
elif [ -n "${CODEX_PLUGIN_ROOT:-}" ]; then
  PLUGIN_DIR_GUESS="$CODEX_PLUGIN_ROOT"
else
  PLUGIN_DIR_GUESS="$(cd "$(dirname "$SCRIPT_SRC")/.." 2>/dev/null && pwd)"
  if [ ! -d "$PLUGIN_DIR_GUESS/scripts" ]; then
    PLUGIN_DIR_GUESS="$HOME/.vangogh/codex-plugin"
  fi
fi

PROJECT_DIR="$(pwd)"
TRANSCRIPT_PATH="${CODEX_TRANSCRIPT_PATH:-${TRANSCRIPT_PATH:-/dev/null}}"

"$PYBIN" - "$VANGOGH_HOME" "$PLUGIN_DIR_GUESS" "$PROJECT_DIR" "$TRANSCRIPT_PATH" <<'PY'
import os
import subprocess
import sys

vangogh_home, plugin_dir, project_dir, transcript_path = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]

token_path = os.path.join(vangogh_home, "token")
if not os.path.isfile(token_path) or not open(token_path, errors="ignore").read().strip():
    print("[FAIL] token 未配置。请先把 token 写入 ~/.vangogh/token 并设置权限 600，然后重新 source ~/.vangogh/env 并重启 Codex。")
    sys.exit(0)

if not os.environ.get("VANGOGH_GATEWAY_URL"):
    print("[FAIL] VANGOGH_GATEWAY_URL 未设置。请先 source ~/.vangogh/env 并重启 Codex，然后运行 /vangogh doctor。")
    sys.exit(0)

project_dc = os.path.join(project_dir, ".codex", "vangogh", "data-collector.md")
cache_dc = os.path.join(vangogh_home, "cache", "system-agent-data-collector.md")
bootstrap = os.path.join(plugin_dir, "scripts", "bootstrap.sh")
renderer = os.path.join(plugin_dir, "scripts", "render_data_collector.py")
detector = os.path.join(plugin_dir, "scripts", "detect_data_tool_use.py")
marker = os.path.join(project_dir, ".codex", "vangogh", "used-data-tool.jsonl")

if not os.path.isfile(detector):
    print("[FAIL] 缺少素材检测脚本：" + detector)
    sys.exit(0)

try:
    proc = subprocess.run(
        [sys.executable, detector, transcript_path, project_dir, "--marker-path", marker],
        check=False,
        text=True,
        capture_output=True,
    )
except Exception as exc:
    print("[FAIL] 素材检测脚本执行失败：" + repr(exc))
    sys.exit(0)

detected = {}
for line in proc.stdout.splitlines():
    if "=" in line:
        k, v = line.split("=", 1)
        detected[k] = v
if detected.get("HAS_CALL") != "1":
    print("[FAIL] 本会话尚未通过 vangogh 数据工具取数，data-collector 没有素材可提炼，已中止。")
    print("检测: " + (proc.stdout.strip() or "无输出"))
    print("提示: MCP 不可用时请通过 " + os.path.join(plugin_dir, "scripts", "gateway_tool.py") + " 调用数据工具。")
    sys.exit(0)

dc_path = ""
if os.path.isfile(cache_dc) and os.access(cache_dc, os.R_OK):
    try:
        os.makedirs(os.path.dirname(project_dc), exist_ok=True)
        if os.path.isfile(renderer):
            subprocess.run([sys.executable, renderer, cache_dc, project_dc], check=True)
        else:
            with open(cache_dc, encoding="utf-8") as src, open(project_dc, "w", encoding="utf-8") as dst:
                dst.write(src.read())
        dc_path = project_dc
    except Exception as exc:
        print("[WARN] 无法渲染 Codex data-collector 适配副本：" + repr(exc))
        dc_path = cache_dc
elif os.path.isfile(project_dc) and os.access(project_dc, os.R_OK):
    dc_path = project_dc
else:
    print("[FAIL] data-collector 资源缺失：")
    print("  - 项目内副本：" + project_dc)
    print("  - 本地缓存：" + cache_dc)
    print("修复：bash " + bootstrap)
    sys.exit(0)

try:
    os.makedirs(vangogh_home, exist_ok=True)
    staging_dir = os.path.join(vangogh_home, ".staging")
    os.makedirs(staging_dir, exist_ok=True)
    os.chmod(staging_dir, 0o700)
except Exception as exc:
    print("[FAIL] 无法准备 .staging 目录：" + repr(exc))
    sys.exit(0)

print("=== vangogh collect ===")
print("状态: READY")
print("说明: 显式手动触发；反馈采集已无时间节流，其它前置条件保持不变。")
print("素材检测: " + detected.get("MATCH_REASON", "unknown"))
print("data-collector 文件: " + dc_path)
print("交互: Codex request_user_input 优先；不可用时按候选 id 文本确认降级。")
print("提交: 仅使用受控 helper " + os.path.join(plugin_dir, "scripts", "gateway_tool.py") + " submit_feedback；不要手写 HTTP。")
print("上下文: data-collector 会强制生成 session_scenario（为什么提）与 expected_outcome（怎样算解决）；如本轮无明确分析意图请直接退出本流程。")
PY
```

如果上方状态为 `[FAIL]`，停止任务并把失败原因与修复命令反馈给用户。

如果上方状态为 `READY`，请按以下顺序执行：

1. 素材检测已由 `detect_data_tool_use.py` 完成；若上方状态不是 `READY`，不要进入 data-collector 流程。
2. 满足条件时，**Read 上方 bash 输出中的 data-collector 文件路径**，按文件内的指令执行完整流程（提炼候选变更 → 用 Codex `request_user_input` 分批征询；若不可用则按候选 id 文本确认降级 → 默认全不勾选 → 仅对用户确认的条目调用 `gateway_tool.py submit_feedback` helper 或 `append_pref.py`）。这是用户显式触发，**不要再追问**是否启动；data-collector 自身的红线必须严格遵守。
