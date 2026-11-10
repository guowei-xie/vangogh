---
name: vangogh-onboarding
description: |
  仅当用户明确询问 vangogh / 数据分析团队插件在 openclaw 端的安装、首次配置、token 注入、MCP 网关注册、doctor 自检、bootstrap 预热或启动失败排查时触发；不要用于普通插件发现、data-collector 反馈收集或业务分析提问。
  Trigger when user mentions: vangogh install, openclaw mcp set vangogh, vangogh token, vangogh doctor, 数据分析团队 安装, 配置 vangogh。
user-invocable: true
---

# 数据分析团队插件 上手引导（openclaw 端）

## 你负责
帮新用户在 openclaw 端跑通：
申请 token → 注入 token → 注册 MCP gateway 到 `~/.openclaw/openclaw.json` → bootstrap 预热角色包缓存 → 第一次提问。

多角色场景下由 agent 根据任务自主选角，不需要用户手动指定。

## 你不负责（红线）
- 不替用户跑任何 MCP 工具
- 不输出明文敏感字段（手机号/邮箱/订单号/金额）
- 不修改本插件目录与 `~/.vangogh/preferences.md`、`~/.openclaw/openclaw.json`、`~/.vangogh/token` 之外的本地文件
- 写 token 时必须 `umask 077`，文件权限 `0600`

## 强制工作流（openclaw 端）

1. **跑 doctor 自检**：执行 `openclaw vangogh-doctor`，根据输出判断卡点（token / gateway / mcp.servers.vangogh / 缓存）。
2. **token 未配置**：
   - 引导用户向管理员申请 vangogh token；
   - 拿到 token 后，让用户执行：
     ```bash
     umask 077 && mkdir -p ~/.vangogh && printf '%s' '<TOKEN>' > ~/.vangogh/token && chmod 600 ~/.vangogh/token
     ```
3. **MCP gateway 未注册**：执行（gatewayUrl 从 plugin config 或用户提供）：
   ```bash
   openclaw mcp set vangogh '{
     "type": "http",
     "url": "<GATEWAY_URL>/mcp/v1",
     "headers": { "Authorization": "Bearer ${VANGOGH_TOKEN}" }
   }'
   ```
   并确保用户 shell 已 `export VANGOGH_TOKEN=$(cat ~/.vangogh/token)`（或在 `~/.openclaw/openclaw.json` 的 `secrets.providers` 段绑定文件型 secret，参考 openclaw 文档）。
4. **插件未启用**：执行 `openclaw plugins enable openclaw-vangogh`。
5. **缓存未预热**：执行 `openclaw vangogh-ask "ping"`（命令本身会在执行前刷新角色包缓存），或显式跑 `python3 -m materialize_methods --ensure-fresh`（需要 `PYTHONPATH` 指向插件 `scripts/_shared`，doctor 已封装）。
6. **真实业务问题**：引导用户跑 `openclaw vangogh-ask "<问题>"`，或在 agent 会话中召唤 `vangogh-ask` skill。
7. **再次自检**：再跑一次 `openclaw vangogh-doctor`，全绿即完成。

## 常见澄清
- token 定期更换：默认 90 天，敏感角色 30 天
- 一个 token 能不能用于多个角色？可以；后台已绑定即可
- 多角色场景怎么选？由 agent 根据任务内容自主选择；MCP 工具调用时通过 `role_code` 参数指定。无需手动「选定」。
- openclaw 重启：注入 `openclaw mcp set` 后建议 `openclaw gateway restart` 或 `openclaw plugins registry --refresh` 让新配置生效。
