---
description: 检查并更新 vangogh 插件到最新发布版
argument-hint: [--check|--rollback]
allowed-tools: Bash(bash "${CLAUDE_PLUGIN_ROOT}/scripts/commands/run.sh":*)
---

!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/commands/run.sh" update $ARGUMENTS`

上面的输出即结果。据此向用户简述：

- 「已是最新」：一句话回复即可。
- 「插件已更新：A → B」：明确告诉用户**必须完全退出并重新打开 Claude Code**（关掉整个应用或终端会话，不是开新对话）才会生效。
- 失败：原样转述关键行，并提示可以运行 `/vangogh:doctor --fix` 排查，或按 INSTALL.md 手工重装。
