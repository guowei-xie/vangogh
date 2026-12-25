---
description: 显式触发 vangogh data-collector 反馈收集流程（与模型自驱采集等价）
argument-hint: (无参数)
allowed-tools: Bash(bash "${CLAUDE_PLUGIN_ROOT}/scripts/commands/run.sh":*), mcp__plugin_vangogh_vangogh__submit_feedback, AskUserQuestion
---

!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/commands/run.sh" collect`

如果上方出现 `[FAIL]`，停止并把原因和修复办法告诉用户。

如果状态为 `READY`：

1. 检查本会话是否至少成功调用过一次 vangogh 的 MCP 工具（工具名形如 `mcp__plugin_vangogh_vangogh__run_query`）。
   - 一次都没有：告诉用户「本会话还没有通过 vangogh 取数，没有可整理的反馈」，结束。
   - 只看到用 curl 等方式直接请求网关、没有 MCP 工具调用：说明 MCP 没有正常注册，请用户先运行 `/vangogh:doctor`，结束。
2. 满足条件时，用 Agent 工具启动子代理（`subagent_type: "vangogh:data-collector"`），在 prompt 里**明确指定 `interactive` 模式**。不要再问用户是否启动。子代理不会向用户提问，只返回一段以 `VANGOGH_COLLECT_CANDIDATES` 开头的候选清单。
3. 收到候选清单后由你来征询：用 AskUserQuestion（`multiSelect: true`）让用户勾选要处理的条目，默认全不勾选；每个选项写清是「反馈给数据分析团队」还是「只记到本地偏好」。清单里「工具/技能描述偏差」那几条直接转告用户，不放进勾选。
4. 按用户勾选执行：
   - 反馈类：运行 `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/collect_stage.py" confirm --batch-id <batch_id> --pick <勾选的编号，如 1,3>`，它输出的 JSON 就是 `submit_feedback` 的参数，原样调用；成功后运行 `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/collect_stage.py" remove --batch-id <batch_id>`。清单里没有 batch_id（旧版代理）时，按清单给出的 staging 文件手工处理。
   - 本地偏好类：运行 `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/append_pref.py" "<小节标题>" <<'TXT'`，下一行起写正文，以单独一行 `TXT` 结束。脚本提示「个人偏好已关闭，未记录」时不要重试，告诉用户这几条没有记，想记先运行 `/vangogh:prefs-tune on`。
   - 一条都没勾：什么都不做，告诉用户已跳过。
5. 最后用一两句话告诉用户提交了几条、记了几条偏好。
