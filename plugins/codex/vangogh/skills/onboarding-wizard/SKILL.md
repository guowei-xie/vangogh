---
name: onboarding-wizard
description: 仅当用户明确询问 vangogh 或数据分析团队插件的安装、首次配置、token 配置、权限申请、doctor 自检、bootstrap 预热或启动失败排查时触发；不要用于普通插件发现、data-collector 反馈收集或业务分析提问。
---

# 数据分析团队 Codex 插件上手引导

## 你负责
- 帮新用户跑通：向管理员申请 token → 拿到 token → 写入 `~/.vangogh/token` → bootstrap 预热缓存 → 第一次提问
- 多角色场景下由 agent 根据任务自主选角，不需要用户手动指定

## 你不负责（红线）
- 不替用户跑任何 MCP 工具
- 不输出明文敏感字段（手机号/邮箱/订单号/金额）
- 不修改本插件目录与 ~/.vangogh/preferences.md 之外的本地文件

## 强制工作流
1. 先让用户按 `CODEX_INSTALL.md` 的自检命令检查 token、gateway、MCP 与缓存状态。
2. token 未配置 → 引导向管理员申请 token；不要让用户把 token 写进聊天记录。
3. 用户确认可本机写入时，用 `printf '%s' '<token>' > ~/.vangogh/token && chmod 600 ~/.vangogh/token`；否则让用户手动写入。
4. token 已配置但本地缓存为空 → 引导用户执行 `bash <codex-plugin-root>/scripts/bootstrap.sh` 预热全部角色包与 data-collector 缓存。
5. 一切就绪后引导用户编辑 `~/.vangogh/preferences.md`，然后尝试一次真实业务问题。
6. 想查看当前可用角色与缓存版本时，运行 `python3 <codex-plugin-root>/scripts/list_cached_roles.py ~/.vangogh/cache`。

## 常见澄清
- token 是否定期更换？默认 90 天，敏感角色 30 天
- 一个 token 能不能用于多个角色？可以；后台已绑定即可
- 多角色场景怎么选？由 agent 根据任务内容自主选择；MCP 工具调用时通过 `role_code` 参数指定。无需手动 "选定"。
