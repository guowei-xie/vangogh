---
description: 自检 vangogh 客户端状态
argument-hint: [--fix]
allowed-tools: Bash
---

```bash
!set +e
# 把整段自检脚本搬到外部 scripts/doctor.sh，避免：
#   1) zsh NOMATCH 导致 ls glob 在 zsh 下报 "no matches found"；
#   2) Claude Code 把内嵌 markdown bash 块通过 eval 包装交给用户 shell（macOS 默认 zsh）
#      执行时，深层 $() + heredoc 嵌套中 cat/tail/sed/awk/tr 偶发 command not found。
# 通过显式 bash 调用，保证脚本始终以 bash 解释。
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-${VANGOGH_PLUGIN_DIR:-$HOME/.vangogh/plugin}}"
DOCTOR_SH=""
for cand in \
  "$PLUGIN_ROOT/scripts/doctor.sh" \
  "$HOME/.vangogh/plugin/scripts/doctor.sh"; do
  if [ -f "$cand" ]; then DOCTOR_SH="$cand"; break; fi
done
if [ -z "$DOCTOR_SH" ]; then
  echo "[FAIL] 未找到 doctor.sh（请重装插件）"
  exit 0
fi

bash "$DOCTOR_SH" "${ARGUMENTS:-}"
```
