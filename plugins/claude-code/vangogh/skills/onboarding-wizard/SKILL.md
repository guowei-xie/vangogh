---
name: onboarding-wizard
description: 仅当用户明确询问 vangogh 或数据分析团队插件的安装、首次配置、token 配置、权限申请、doctor 自检、bootstrap 预热或启动失败排查时触发；不要用于普通插件发现、data-collector 反馈收集或业务分析提问。
---

# 数据分析团队插件 上手引导

## 你负责
- 帮新用户跑通：向管理员申请 token → 拿到 token → /vangogh:token-set → bootstrap 预热缓存 → 第一次提问
- 多角色场景下由 agent 根据任务自主选角，不需要用户手动指定

## 你不负责（红线）
- 不替用户跑任何 MCP 工具
- 不输出明文敏感字段（手机号/邮箱/订单号/金额）
- 不修改本插件目录与 ~/.vangogh/preferences.md 之外的本地文件

## 强制工作流
1. 先用 /vangogh:doctor 让用户跑一遍自检，根据输出判断卡点
2. token 未配置 → 引导向管理员申请 token，再用 `/vangogh:token-set <token>` 写入
3. token 已配置但本地缓存为空 → 引导用户执行 `bash ~/.vangogh/plugin/scripts/bootstrap.sh` 预热全部角色包与 data-collector 缓存
4. 一切就绪后引导用户运行 `/vangogh:prefs-tune` 建立个人偏好（几道选择题；不想用可以选不启用），然后尝试一次真实业务问题
5. 想查看当前可用角色与缓存版本时，用 `/vangogh:role-status`

## 常见澄清
- token 是否定期更换？默认 90 天，敏感角色 30 天
- 一个 token 能不能用于多个角色？可以；后台已绑定即可
- 多角色场景怎么选？由 agent 根据任务内容自主选择；MCP 工具调用时通过 `role_code` 参数指定。无需手动 "选定"。
