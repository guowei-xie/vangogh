---
description: 自检 vangogh 客户端状态
argument-hint: [--fix]
allowed-tools: Bash(bash "${CLAUDE_PLUGIN_ROOT}/scripts/commands/run.sh":*)
---

!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/commands/run.sh" doctor $ARGUMENTS`

把上面的自检结果简要告诉用户：全部通过就一句话；有 `[FAIL]` 或 `[WARN]` 的，逐条说明问题和对应的修复办法。
