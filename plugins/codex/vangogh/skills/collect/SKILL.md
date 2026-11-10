---
name: collect
description: 当用户输入 /vangogh collect、collector、data-collector、反馈收集、候选变更提炼，或要求立即整理本轮 vangogh 取数反馈时触发；路由到 /vangogh collect。
---

# vangogh data-collector 入口

## 你负责
- 将显式反馈收集、候选变更提炼、data-collector 相关请求路由到 `/vangogh collect`。
- 保持 `/vangogh collect` 的素材检测规则：本会话没有成功使用 vangogh 数据工具时中止，不做空采集。

## 执行规则
1. 用户明确要求反馈收集时，等价执行 `/vangogh collect`。
2. 不自行绕过检测脚本，也不在用户未确认时调用 `submit_feedback` 或写入本地偏好。
3. 普通业务取数问题交给 `ask`；安装、token、权限、bootstrap 问题交给 `onboarding-wizard` 或 `doctor`。
