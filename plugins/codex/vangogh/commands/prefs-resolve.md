---
description: 处理偏好同步冲突（4 选 1：保本地 / 取远端 / 让 agent 合并 / 暂不处理）
argument-hint: (无参数)
---

检测当前是否处于"本地与服务端偏好冲突"状态，输出本地路径、远端备份路径、unified diff，由 Agent 提示用户做四选一。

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

PLUGIN_ROOT="${CODEX_PLUGIN_ROOT:-${VANGOGH_PLUGIN_DIR:-$HOME/.vangogh/codex-plugin}}"
SYNC_PREF=""
for cand in \
  "$PLUGIN_ROOT/scripts/_shared/sync_pref.py" \
  "$PLUGIN_ROOT/scripts/../../../_shared/sync_pref.py" \
  "$HOME/.vangogh/codex-plugin/scripts/_shared/sync_pref.py"; do
  if [ -f "$cand" ]; then SYNC_PREF="$cand"; break; fi
done

VANGOGH_HOME="${VANGOGH_HOME:-$HOME/.vangogh}"
LOCAL_PATH="$VANGOGH_HOME/preferences.md"
META_PATH="$VANGOGH_HOME/preferences.meta.json"

REMOTE_PATH=""
if [ -r "$META_PATH" ]; then
  REMOTE_PATH=$("$PYBIN" -c "
import json, sys
try:
    print(json.load(open(sys.argv[1])).get('last_conflict_remote_path') or '')
except Exception:
    pass
" "$META_PATH")
fi
if [ -z "$REMOTE_PATH" ] || [ ! -r "$REMOTE_PATH" ]; then
  REMOTE_PATH=$(ls -1t "$VANGOGH_HOME"/preferences.remote-*.md 2>/dev/null | head -1)
fi

if [ -z "$REMOTE_PATH" ] || [ ! -r "$REMOTE_PATH" ]; then
  echo "=== prefs-resolve: NO_CONFLICT ==="
  echo "未检测到未处理的冲突备份（preferences.remote-*.md）。"
  exit 0
fi

echo "=== prefs-resolve: CONFLICT ==="
echo "LOCAL_PATH=$LOCAL_PATH"
echo "REMOTE_PATH=$REMOTE_PATH"
echo
if [ -r "$META_PATH" ]; then
  echo "--- meta ---"
  cat "$META_PATH"
  echo
fi
echo "--- diff (LOCAL → REMOTE, 截断 200 行) ---"
diff -u "$LOCAL_PATH" "$REMOTE_PATH" 2>/dev/null | head -n 200
echo "--- end diff ---"
```

如果上方输出 `NO_CONFLICT`，直接告知用户"未检测到冲突"后结束。

如果输出 `CONFLICT`，让用户在以下四个选项中选一个，**不要替用户决定**：

1. **保留本地（Local wins）**：删 `REMOTE_PATH`；清理 meta 中的冲突字段；跑 `"$PYBIN" <SYNC_PREF> pull` 拿到最新 server.version 后再跑 `"$PYBIN" <SYNC_PREF> push`。
2. **取用远端（Remote wins）**：用 `REMOTE_PATH` 覆盖 `LOCAL_PATH`，删 `REMOTE_PATH`，跑 `"$PYBIN" <SYNC_PREF> pull` 对齐 meta。
3. **让 Agent 合并（Merge by agent）**：读两份文件按 markdown section 合并（同 section 冲突条目并排标注 `<!-- LOCAL -->` / `<!-- REMOTE -->`），写到 `LOCAL_PATH`，删 `REMOTE_PATH`，先 pull 再 push。
4. **暂不处理（Skip）**：保留 `preferences.remote-*.md` 不动。

执行前先用一句话告诉用户你要做什么，结束后用一行摘要回报。
