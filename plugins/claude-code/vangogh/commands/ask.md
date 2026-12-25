---
description: 显式使用 vangogh 插件完成一次问答或分析任务
argument-hint: [--roles role1,role2] <question>
allowed-tools: Bash(bash "${CLAUDE_PLUGIN_ROOT}/scripts/commands/run.sh":*), Bash(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/_shared/vangogh_export.py":*), mcp__plugin_vangogh_vangogh__list_role_packs, mcp__plugin_vangogh_vangogh__list_tables, mcp__plugin_vangogh_vangogh__describe_table, mcp__plugin_vangogh_vangogh__run_query, mcp__plugin_vangogh_vangogh__run_template_sql, mcp__plugin_vangogh_vangogh__check_role_reachability
---

!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/commands/run.sh" ask`

用户的问题与参数：$ARGUMENTS

上面是本轮的前置检查结果。

- 出现 `[FAIL]`：停止，把原因和修复办法原样告诉用户。
- 状态为 `READY`：按下面的规则选角色，然后用 vangogh 的 MCP 工具取数并回答。

**选角色**
- 参数里带了 `--roles a,b`：只在这几个角色里选；其中有不在「可用角色」里的，告诉用户并停止。
- 没带：对照每个可用角色的说明判断它是否覆盖这个问题。role_code 必须逐字使用 list_role_packs 返回的角色编码；只有一个角色时一律用它；多个角色时能从问题明确判断就直接选用并在回复里说明用了哪个，拿不准先问用户。拿不准时用 AskUserQuestion 让用户选。
  没有角色覆盖这个问题时，告诉用户当前授权的角色范围不包含它，不要硬选一个。
- 选定后，本轮所有 MCP 调用的 `role_code` 都用这个角色；跨角色的问题按角色分别取数再综合。
- 处理某个角色的任务前，先用 Skill 工具加载同名角色 skill，按其中的口径与 SQL 规范取数。

**取数约束**：只用已注册的 vangogh MCP 工具（run_query、run_template_sql、describe_table 等），不要为了探测工具而盲发请求。工具不可用时按上面的 `[FAIL]` 处理，不要改用 curl 等方式绕过。

**大量明细**：结果最前面出现 warning（被截断）而用户确实要全量明细时，先告诉用户总行数，征得同意后按角色技能「本机说明」里「导出大量明细」的命令把结果存成本地 CSV，只看它返回的摘要；不要分页把明细拉进对话。
