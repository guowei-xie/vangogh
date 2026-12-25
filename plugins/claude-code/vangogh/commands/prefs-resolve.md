---
description: 比对本机与服务端的个人偏好，合并或按用户选择处理分歧
argument-hint: (无参数)
allowed-tools: Bash(bash "${CLAUDE_PLUGIN_ROOT}/scripts/commands/run.sh":*), Bash(python3 *sync_pref.py resolve *)
---

!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/commands/run.sh" prefs-resolve`

如果上方显示「一致，无需处理」，告诉用户后结束。

否则按差异处理（命令里的脚本路径用上面输出所在插件的 `scripts/_shared/sync_pref.py`，即 `${CLAUDE_PLUGIN_ROOT}/scripts/_shared/sync_pref.py`）：

1. **先说明哪里不一致**：用一两句话告诉用户两边各多了什么、改了什么。
2. **只是互补**（各写了不同的习惯，没有互相矛盾）：合并成一份（不超过 1000 字，去掉重复），通过 stdin 传给
   `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/_shared/sync_pref.py" resolve merged` 写回，再用一句话告诉用户合并了什么。
3. **有互相矛盾的条目**：把矛盾点逐条列出来，用 AskUserQuestion 让用户选：保留本机（`resolve local`）、采用服务端（`resolve remote`）、或按用户的说法合并（`resolve merged`）。**不要替用户决定矛盾的部分。**
4. 写回后脚本会同时更新本机和服务端，并给原来的本机版本留一份备份（`~/.vangogh/preferences.bak.md`）。
