---
name: ask
description: 当用户输入 /vangogh、/数据分析团队、+vangogh，或希望使用 vangogh/数据分析团队插件做业务分析、经营分析、指标查询、SQL 取数、数据诊断、报表分析时触发；业务问题优先调用 /vangogh ask，插件发现型输入展示 ask / collect / doctor。
---

# vangogh 业务提问入口

## 你负责
- 将业务分析、经营分析、指标查询、SQL 取数、数据诊断和报表分析问题路由到 `/vangogh ask`。
- 如果用户只输入 `/vangogh`、`/数据分析团队`、`+vangogh`、`vangogh` 或 `数据分析团队`，展示 `/vangogh ask`、`/vangogh collect`、`/vangogh doctor` 三个常用入口。
- 用户没有指定 `role_code` 时，由 agent 根据问题自动选择最合适的角色。

## 推荐展示
- `/vangogh ask <question>`：调用分析角色包完成业务问答或数据分析。
- `/vangogh ask --roles role1,role2 <question>`：限定本次问题的角色范围。
- `/vangogh collect`：显式触发 data-collector 反馈收集；无本会话取数素材时会中止。
- `/vangogh doctor`：用于安装、token、gateway、MCP 或缓存自检。

## 执行规则
1. 对明确业务问题，等价使用 `/vangogh ask <question>` 的约束继续处理。
2. 对只有插件名、没有问题内容的输入，展示 ask、collect、doctor 三个可选项，ask 放在第一位。
3. 不把普通业务问题转给 `onboarding-wizard`；只有安装配置类问题才使用新手引导。
