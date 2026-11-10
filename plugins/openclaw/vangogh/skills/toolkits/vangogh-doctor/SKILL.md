---
name: vangogh-doctor
description: |
  自检 vangogh 客户端状态（openclaw 端）：token / gateway URL / MCP servers.vangogh 注册 / 偏好同步 / 角色包缓存版本。
  Trigger when user mentions: vangogh doctor, vangogh 自检, vangogh 健康检查, 排查 vangogh 启动失败。
user-invocable: true
---

# vangogh doctor（openclaw 端）

## 用途
快速判断 openclaw 客户端是否能正常使用 vangogh：token 落盘、gateway URL 配置、`mcp.servers.vangogh` 是否注册、偏好同步状态、角色包缓存版本。

## 调用方式
直接跑 CLI：`openclaw vangogh-doctor`（由本插件的 `registerCli` 暴露）。Agent 也可以在会话内召唤本 skill，再用 Bash 工具运行同样的命令并解读输出。

## 输出字段
- `token`：`~/.vangogh/token` 是否存在、大小
- `state-dir`：`~/.vangogh` 是否初始化
- `gateway-url`：`plugins.entries.openclaw-vangogh.config.gatewayUrl` 是否配置
- `mcp-config`：`~/.openclaw/openclaw.json` 的 `mcp.servers.vangogh` 是否注册
- `prefs-sync`：调用 `_shared/sync_pref.py --status` 输出的同步状态

## 红线
- 不直接修改 token / 偏好 / openclaw.json；发现问题只输出建议，由 onboarding 向导或用户自己处理
- 不在 doctor 上下文里调远端 MCP 工具，避免在故障态做无意义放大
- 不输出明文 token 内容，只输出长度 / 是否存在
