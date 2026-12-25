---
name: vangogh-manage
description: 配置 vangogh token、查看角色、同步或追加偏好，并检查插件更新。
---

从本技能目录向上两级定位插件根。安装和首次设置按插件中的 INSTALL.md。下文的「插件命令」：macOS/Linux 为 `/bin/sh "<插件根>/scripts/vangogh.sh"`；Windows（PowerShell）为 `& "<插件根>\scripts\vangogh.cmd"`。用插件命令加以下操作。Windows 上凡是要从 stdin 提供内容的操作，先把内容写进 UTF-8 文件，再在命令里加 `--input-file <文件>`，不要用管道传入（中文会变成问号）。

| 操作 | 参数 |
|---|---|
| 配置或轮换 token | 用户有终端时，请用户自己运行 `token-set` 隐藏输入；用户把 token 交给你时，用 `token-set --stdin` 从标准输入传入（写入前会先向网关验证），不要在回复里复述 token |
| 查看角色 | `role-status` |
| 查看或同步偏好 | `pref status`、`pref pull`、`pref push` |
| 偏好同步开关 | `pref set-sync on` 或 `pref set-sync off` |
| 追加个人偏好 | `pref append "<标题>"`，正文从 stdin 提供 |
| 解决偏好冲突 | 先 `pref resolve show`，按用户选择执行 `pref resolve local`、`pref resolve remote` 或从 stdin 提供 `pref resolve merged` |
| 检查版本 | `update` |
| 更新到最新版 | `update --apply`：下载、校验、重装一步完成。要联网并写入 ~/.codex，在 Codex 里运行会请求批准，也可以请用户在自己的终端运行；完成后请用户重启 Codex 并重新审阅 vangogh 的 hook |
