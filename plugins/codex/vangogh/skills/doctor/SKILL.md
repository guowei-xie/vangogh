---
name: doctor
description: 当用户输入 /vangogh doctor、doctor、自检、安装检查、token 检查、gateway 检查、MCP 检查、hook 检查、角色缓存检查、data-collector 链路检查，或询问 vangogh Codex 插件是否安装正确时触发；路由到 /vangogh doctor。
---

# vangogh Codex 自检入口

## 你负责
- 将安装状态、环境变量、token、gateway、MCP、角色缓存、hook 和 data-collector 链路相关问题路由到 `/vangogh doctor`。
- 用户要求自动修复可修复项时，等价执行 `/vangogh doctor --fix`；否则只运行普通自检。
- 只处理 Codex 客户端插件状态，不修改 Claude Code、openclaw 或服务端配置。

## 执行规则
1. 安装、配置、缓存、MCP、hook 或 data-collector 链路问题，优先执行 `/vangogh doctor`。
2. 普通业务分析问题交给 `ask`；显式整理反馈候选交给 `collect`。
3. 不要求用户把 token 发到聊天里；token 只应写入本机 `~/.vangogh/token`。
