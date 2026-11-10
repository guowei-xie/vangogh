---
description: 个人偏好与服务端同步（拉取 / 切开关 / 看状态）
argument-hint: [pull | --on | --off | --status]
allowed-tools: Bash
---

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

ACTION="${ARGUMENTS:-pull}"
ACTION="$(echo "$ACTION" | tr -d ' ')"

PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-${VANGOGH_PLUGIN_DIR:-$HOME/.vangogh/plugin}}"
SYNC_PREF=""
for cand in \
  "$PLUGIN_ROOT/scripts/_shared/sync_pref.py" \
  "$PLUGIN_ROOT/scripts/../../../_shared/sync_pref.py" \
  "$HOME/.vangogh/plugin/scripts/_shared/sync_pref.py"; do
  if [ -f "$cand" ]; then SYNC_PREF="$cand"; break; fi
done
if [ -z "$SYNC_PREF" ]; then
  echo "[FAIL] 未找到 sync_pref.py（请重装插件或运行 /vangogh:doctor）"
  exit 0
fi

export VANGOGH_SOURCE_CLIENT="${VANGOGH_SOURCE_CLIENT:-claude}"

case "$ACTION" in
  pull|"")     "$PYBIN" "$SYNC_PREF" pull ;;
  --on|on)     "$PYBIN" "$SYNC_PREF" set-sync on ;;
  --off|off)   "$PYBIN" "$SYNC_PREF" set-sync off ;;
  --status|status) "$PYBIN" "$SYNC_PREF" status ;;
  *)
    echo "[FAIL] 未知参数 '$ACTION'。用法："
    echo "  /vangogh:prefs-sync              # 拉取（默认）"
    echo "  /vangogh:prefs-sync --on         # 开启同步并立即拉取"
    echo "  /vangogh:prefs-sync --off        # 关闭同步（保留本地）"
    echo "  /vangogh:prefs-sync --status     # 打印同步状态"
    ;;
esac
```

读取上方 sync_pref 输出：

- 看到 `[sync-pref] PREF_CONFLICT` 或 `冲突：本地与远端各自有改动` → 提示用户跑 `/vangogh:prefs-resolve` 处理冲突，不要自动覆盖。
- 看到 `not_modified` / `ok` → 静默完成即可，无需追问。
- 看到 `跳过：NO_GATEWAY_OR_TOKEN` 或 `NETWORK_ERROR` → 提示用户检查网络 / token，并指引 `/vangogh:doctor`。
