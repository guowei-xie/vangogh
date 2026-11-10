---
description: 检查并更新 vangogh 插件到最新发布版
argument-hint: [--check|--rollback]
allowed-tools: Bash
---

```bash
!set +e
# 与 doctor.md 同构：显式 bash/python 调外部脚本，避免 zsh glob 与 eval 包装带来的偶发失败。
# 无参数 = --now（检查 → 下载校验 → 原子换目录）；--check 只报差异；--rollback 换回上一版。
__VANGOGH_COMPAT_LOADED=1
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-${VANGOGH_PLUGIN_DIR:-$HOME/.vangogh/plugin}}"
for _wc in "$PLUGIN_ROOT/scripts/_shared/windows_compat.sh" \
           "$PLUGIN_ROOT/../../_shared/windows_compat.sh"; do
  [ -r "$_wc" ] && . "$_wc" && break
done
if command -v vangogh_detect_python >/dev/null 2>&1; then
  PYBIN=$(vangogh_detect_python) || { printf '%s\n' "[FAIL] 未找到可用 Python 解释器"; exit 0; }
  vangogh_python_env
else
  PYBIN="python3"
fi

SELF_UPDATE=""
for cand in \
  "$PLUGIN_ROOT/scripts/_shared/self_update.py" \
  "$PLUGIN_ROOT/../../_shared/self_update.py" \
  "$HOME/.vangogh/plugin/scripts/_shared/self_update.py"; do
  if [ -f "$cand" ]; then SELF_UPDATE="$cand"; break; fi
done
if [ -z "$SELF_UPDATE" ]; then
  # 0.1.11 及更早的包里没有自更新器：这类存量安装必须手工重装一次才能进入自动更新轨道。
  # 直接把可执行的命令打出来，别让用户去翻文档。
  GW=$(sed -n 's/^export VANGOGH_GATEWAY_URL="\(.*\)"$/\1/p' "${VANGOGH_HOME:-$HOME/.vangogh}/env" 2>/dev/null | head -1)
  echo "[FAIL] 当前插件版本过旧（不含自更新器），需要手工重装一次，此后即可自动更新："
  if [ -n "$GW" ]; then
    echo "  curl -fsSL $GW/download/claude-plugin/install-desktop.sh -o /tmp/vangogh-install.sh && bash /tmp/vangogh-install.sh"
    echo "  （复用现有 ~/.vangogh/token，不需要重新申请）"
  else
    echo "  未能从 ~/.vangogh/env 解析网关地址，请参考 INSTALL.md 或联系运营。"
  fi
  exit 0
fi

ACTION="--now"
case "${ARGUMENTS:-}" in
  *--check*)    ACTION="--check" ;;
  *--rollback*) ACTION="--rollback" ;;
esac

"$PYBIN" "$SELF_UPDATE" "$ACTION" --kind claude --plugin-dir "$PLUGIN_ROOT"
```

上面的输出即结果。请据此向用户简述：

- 出现「已是最新」→ 一句话回复即可，不必展开。
- 出现「插件已更新：A → B」→ 明确告诉用户**必须完全退出并重启 Claude Code**（关掉整个应用 /
  终端会话，不是开新对话）才会加载新的命令、技能与 hook。
- 出现失败信息 → 原样转述关键行，并提示可改用 `/vangogh:doctor --fix` 排查，或按 INSTALL.md 手工重装。
