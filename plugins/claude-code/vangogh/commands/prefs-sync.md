---
description: 个人偏好与服务端同步（拉取 / 切开关 / 看状态）
argument-hint: [pull | --on | --off | --status]
allowed-tools: Bash(bash "${CLAUDE_PLUGIN_ROOT}/scripts/commands/run.sh":*)
---

!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/commands/run.sh" prefs-sync $ARGUMENTS`

读上面的输出：

- 提示「本地与服务端的偏好不一致」：运行 `/vangogh:prefs-resolve` 比对并处理，不要直接覆盖任何一边。
- 提示超过字数上限：告诉用户需要精简，可以用 `/vangogh:prefs-edit` 让你帮忙精简。
- `跳过：NO_GATEWAY_OR_TOKEN` 或 `NETWORK_ERROR`：提示用户检查网络或 token，并建议运行 `/vangogh:doctor`。
- 其它情况：一句话告诉用户结果。
