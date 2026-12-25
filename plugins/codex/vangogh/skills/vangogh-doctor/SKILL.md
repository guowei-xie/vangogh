---
name: vangogh-doctor
description: 检查 vangogh 在 Codex 中的凭据、网关、角色和启动 hook。
---

从本技能目录向上两级定位插件根。下文的「插件命令」：macOS/Linux 为 `/bin/sh "<插件根>/scripts/vangogh.sh"`；Windows（PowerShell）为 `& "<插件根>\scripts\vangogh.cmd"`。运行 `插件命令 doctor`。根据结果报告连接、角色与 hook 的情况。当前会话仍缺 MCP 工具时请用户重启客户端并复查插件和 MCP 列表。缺少 token 时请用户在自己的终端运行安装文档中的 token-set。
