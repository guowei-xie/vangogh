---
description: 自检 vangogh Codex 客户端状态
argument-hint: [--fix]
---

```bash
!set +e
# 把整段自检脚本搬到外部 scripts/doctor.sh，避免 zsh NOMATCH +
# 客户端 eval 包装层在深层 $()/heredoc 上下文中丢失 cat/tail/sed/awk/tr 的根因。
PLUGIN_ROOT="${VANGOGH_PLUGIN_DIR:-${CODEX_PLUGIN_ROOT:-$HOME/.vangogh/codex-plugin}}"
DOCTOR_SH=""
for cand in \
  "$PLUGIN_ROOT/scripts/doctor.sh" \
  "$HOME/.vangogh/codex-plugin/scripts/doctor.sh"; do
  if [ -f "$cand" ]; then DOCTOR_SH="$cand"; break; fi
done
if [ -z "$DOCTOR_SH" ]; then
  echo "[FAIL] 未找到 doctor.sh（请重装插件）"
  exit 0
fi

bash "$DOCTOR_SH" "${ARGUMENTS:-}"
```
