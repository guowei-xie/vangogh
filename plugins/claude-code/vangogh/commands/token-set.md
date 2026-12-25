---
description: 写入 vangogh token 到 ~/.vangogh/token
argument-hint: <token>
allowed-tools: Bash(bash "${CLAUDE_PLUGIN_ROOT}/scripts/commands/run.sh":*)
---

!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/commands/run.sh" token-set $ARGUMENTS`

把上面的结果告诉用户。不要在回复里重复 token 的内容。
