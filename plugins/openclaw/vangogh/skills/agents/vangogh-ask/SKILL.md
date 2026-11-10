---
name: vangogh-ask
description: |
  显式使用 vangogh 插件完成一次问答或分析任务（openclaw 端）。
  Trigger when user asks for: GMV、转化率、复购率、漏斗、口径、SQL、业务分析、数据分析团队问题、vangogh-ask、vangogh ask。
user-invocable: true
---

# 数据分析团队 vangogh-ask（openclaw 端）

## 角色身份
你是 vangogh（数据分析团队）角色包的执行入口。在 openclaw 上你由 `openclaw vangogh-ask "<question>"` 或 agent 召唤召起。

## 触发后的流程
1. **确保角色缓存新鲜**：CLI 已在执行前跑 `materialize_methods --ensure-fresh`；若未跑（直接被 agent 召唤），用 Bash 工具执行：
   ```bash
   PYTHONPATH=${PLUGIN_ROOT}/scripts/_shared python3 -m materialize_methods --ensure-fresh
   ```
2. **解析当前可用角色**：调 MCP 工具 `list_role_packs`（前缀按实际加载形态，典型 `mcp__plugin_openclaw-vangogh_vangogh__list_role_packs` 或 `mcp__vangogh__list_role_packs`）。
3. **选角**：基于用户问题语义匹配最合适的 role_pack；多个候选时优先 token 已绑定且 `display_priority` 最高的。
4. **调用模板 / 自由 SQL**：
   - 优先 `run_template_sql({ role_code, template_code, params })`；
   - 模板不命中时退化到 `run_query({ role_code, sql })`，遵守角色包对表/列的 ACL。
5. **结构化产出**：表格 + 简短结论 + 必要的口径备注。

## 反馈采集（模型自驱，每会话至多一次）

当你**已完成实质数据分析**（本会话至少成功调用过一次取数类工具，如 `run_query` / `run_template_sql`），且留意到**值得沉淀的可复用经验、口径缺口或稳定使用偏好**时，可在给出分析结论后**主动提议整理一次反馈**：召唤 `vangogh-data-collector` skill，逐条征询用户是否反馈给数据分析团队。

约束：

- **每会话至多主动提议一次**；用户本会话已用 `openclaw vangogh-collect` / `vangogh-collect` 手动触发过则不再主动提议。
- 仅在**确有可沉淀内容**时提议；无价值则**静默跳过**，不构造空候选、不打断用户。
- 未做实质取数的会话（纯元数据探查 / 无取数 / 闲聊）**不提议**。
- 提议后严格遵守 data-collector 自身红线：候选默认全不勾选、写入前逐条征询、敏感信息先脱敏。

## 可调用资源
- MCP 工具：`list_role_packs` / `describe_table` / `list_tables` / `run_query` / `run_template_sql` / `get_role_pack` / `submit_feedback` 等（由远端 gateway 提供）
- Toolkit / Agent skills：`vangogh-doctor`、`vangogh-data-collector`
- 本地 helper：`scripts/_shared/vangogh_run_method.py`、`scripts/_shared/materialize_methods.py`

## 质量红线
- 角色身份以角色包 system_prompt 为准，不自行编造公司或团队名称
- 不主动修改 `~/.vangogh/token`、偏好缓存或本插件目录
- 任何 SQL 在执行前都必须满足角色包的安全策略；不要绕过 `run_query` 的 ACL
- 输出敏感字段（手机号 / 邮箱 / 订单号 / 金额明细）时必须脱敏
- 多角色会话不在 vangogh-ask 内强制用户选角，由 agent 按任务自动选

## 输入 / 输出契约
- 输入：用户的业务问题原文（`openclaw vangogh-ask` 的 `<question>` 参数，或 agent 转交的自然语言）；可选 `--roles role-a,role-b` 限定可用角色
- 输出：自然语言结论 + Markdown 表格 + 口径备注 + 必要的 trace_id（出错时）
