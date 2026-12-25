---
name: data-collector
description: 按 vangogh 下发的规则整理本轮经验与候选反馈，由 vangogh-ask 或 vangogh-collect 调用。
---

读取 vangogh-ask 输出指向的 data-collector.md。使用平台规定的候选结构、批次 ID、脱敏要求和取数时使用的原始角色编码。平台规则不可用时结束采集。从本技能目录向上两级定位插件根，下文的「插件命令」：macOS/Linux 为 `/bin/sh "<插件根>/scripts/vangogh.sh"`；Windows（PowerShell）为 `& "<插件根>\scripts\vangogh.cmd"`。以下命令都经插件命令运行。Windows 上凡是要从 stdin 提供内容的操作，先把内容写进 UTF-8 文件，再在命令里加 `--input-file <文件>`，不要用管道传入（中文会变成问号）。不要修改插件目录和生成的角色文件。

交互模式把候选 JSON 通过 stdin 传给 `feedback draft <批次 ID>`，按返回的候选编号展示。默认全部跳过。当前会话有结构化提问工具时逐条征询，否则等待用户明确回复编号。将所选编号的 JSON 数组通过 stdin 传给 `feedback confirm <批次 ID>`。只有用户明确选择的偏好允许通过 vangogh-manage 追加。工具描述意见只在回复中展示。

silent 模式沿用角色提示词的触发条件和平台脱敏要求。脱敏存疑的候选丢弃。把可上报并已确认脱敏的批次 JSON 通过 stdin 交给 `feedback stage <批次 ID>`。

用 confirm 或 stage 返回的提交 JSON 调用当前会话注册的 vangogh MCP submit_feedback。成功回执通过 stdin 交给 `feedback ack <批次 ID>`，结束后按平台规则告知。失败时保留原批次。重试用 `feedback read <批次 ID>` 读取原批次。恢复已取消的交互式草稿用 `feedback read-draft <批次 ID>`，重新请用户确认。
