---
description: 查看并修改个人偏好（由 Claude 按你的描述改写，自动同步到服务端）
argument-hint: [想怎么改]
allowed-tools: Bash(bash "${CLAUDE_PLUGIN_ROOT}/scripts/commands/run.sh":*), Bash(python3 *sync_pref.py set*)
---

!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/commands/run.sh" prefs-edit`

用户的要求：$ARGUMENTS

上面是当前偏好的全文和字数。

1. 用户没说怎么改：先简要复述现有偏好，问用户想增加、修改或删除哪些。
2. 按用户的意思改写全文：保持简洁、去掉示例行（以「例：」开头的）和重复内容，总长不超过 1000 字。
3. 把改写后的全文给用户看一眼，确认后通过 stdin 传给
   `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/_shared/sync_pref.py" set`
   写入。脚本会留一份旧版备份并推送到服务端。
4. 输出提示超出字数，就继续精简后再写。
