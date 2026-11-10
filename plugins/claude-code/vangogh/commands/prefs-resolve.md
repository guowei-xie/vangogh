---
description: 处理偏好同步冲突（4 选 1：保本地 / 取远端 / 让 agent 合并 / 暂不处理）
argument-hint: (无参数)
allowed-tools: Bash
---

检测当前是否处于"本地与服务端偏好冲突"状态，输出本地路径、远端备份路径、unified diff，由 Claude 提示用户做四选一。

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

PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-${VANGOGH_PLUGIN_DIR:-$HOME/.vangogh/plugin}}"
SYNC_PREF=""
for cand in \
  "$PLUGIN_ROOT/scripts/_shared/sync_pref.py" \
  "$PLUGIN_ROOT/scripts/../../../_shared/sync_pref.py" \
  "$HOME/.vangogh/plugin/scripts/_shared/sync_pref.py"; do
  if [ -f "$cand" ]; then SYNC_PREF="$cand"; break; fi
done

VANGOGH_HOME="${VANGOGH_HOME:-$HOME/.vangogh}"
LOCAL_PATH="$VANGOGH_HOME/preferences.md"
META_PATH="$VANGOGH_HOME/preferences.meta.json"

# 1) 读 meta，定位 remote 备份文件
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

# 兜底：扫最近的 preferences.remote-*.md
if [ -z "$REMOTE_PATH" ] || [ ! -r "$REMOTE_PATH" ]; then
  REMOTE_PATH=$(ls -1t "$VANGOGH_HOME"/preferences.remote-*.md 2>/dev/null | head -1)
fi

if [ -z "$REMOTE_PATH" ] || [ ! -r "$REMOTE_PATH" ]; then
  echo "=== prefs-resolve: NO_CONFLICT ==="
  echo "未检测到未处理的冲突备份（preferences.remote-*.md）。"
  echo "如怀疑漏检，运行 /vangogh:prefs-sync --status 查看 last_conflict_at 字段。"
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

如果上方输出 `NO_CONFLICT`，直接告知用户"未检测到冲突"后结束，不要继续。

如果上方输出 `CONFLICT`，用 AskUserQuestion 让用户在四种处理方式中选一种，**禁止替用户决定**：

1. **保留本地（Local wins）**：删除 `REMOTE_PATH`，把 base_version 提到 server 当前值（直接读 meta 里的 `last_conflict_at` 之后的 server_version——不易拿到时，最简单做法是再跑一次 `/vangogh:prefs-sync` 让本地拿到最新 server.version 后再 `"$PYBIN" $SYNC_PREF push`）。具体步骤：
   - 删 `REMOTE_PATH`
   - 把 meta.json 里的 `dirty` 置为 true，`last_conflict_at`、`last_conflict_remote_path` 字段删掉
   - 跑 `"$PYBIN" <SYNC_PREF> pull`（拉新 server.version 进 meta）→ 再跑 `"$PYBIN" <SYNC_PREF> push`（把本地推上去）
2. **取用远端（Remote wins）**：用 `REMOTE_PATH` 覆盖 `LOCAL_PATH`（保留 600 权限），删 `REMOTE_PATH`，跑 `"$PYBIN" <SYNC_PREF> pull` 同步 meta。
3. **让 Agent 合并（Merge by agent）**：你（Claude）来执行：
   a. Read 两份文件，按 markdown section 合并：保留双方共有 section 的并集；同 section 内有冲突的条目并排标注 `<!-- LOCAL -->` 和 `<!-- REMOTE -->` 让用户后续复核。
   b. Write 合并稿到 `LOCAL_PATH`（保留 600 权限）。
   c. 删 `REMOTE_PATH`。
   d. 先跑 `"$PYBIN" <SYNC_PREF> pull` 让 meta.version 对齐 server，再跑 `"$PYBIN" <SYNC_PREF> push` 推合并稿；若再次 `PREF_CONFLICT`，提示用户等几秒重试（说明同期有其它客户端在写）。
   e. 完成后告诉用户哪些 section 加了 `<!-- LOCAL/REMOTE -->` 注释、建议跑 `/vangogh:prefs-edit` 复核。
4. **暂不处理（Skip）**：什么也不做。提示用户 `preferences.remote-*.md` 会一直留在 `$VANGOGH_HOME` 直到下次主动处理。

执行任何一支时，先用一两句话告知用户你要做什么，再实际执行；命令结束后用一行摘要回报（如 `已用远端覆盖本地，version=12`）。
