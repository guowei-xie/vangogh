---
name: vangogh-ask
description: 使用 vangogh 已授权的分析角色包取数和分析业务问题。
---

从本技能目录向上两级定位插件根目录。下文的「插件命令」：macOS/Linux 为 `/bin/sh "<插件根>/scripts/vangogh.sh"`；Windows（PowerShell）为 `& "<插件根>\scripts\vangogh.cmd"`。已授权的角色会在会话启动时注册成 `vangogh-role-<角色编码>` 技能（含角色提示词和本机说明）：当前会话有合适的角色技能时直接用它，不必再运行本技能。没有时（新角色要到下一个会话才出现）运行 `插件命令 ask`，按输出选择授权角色：role_code 必须逐字使用 list_role_packs 返回的角色编码；只有一个角色时一律用它；多个角色时能从问题明确判断就直接选用并在回复里说明用了哪个，拿不准先问用户。选定后读取该角色目录下的 `system_prompt.md`（输出里给出了路径）。启动上下文不含角色提示词，回答前必须先完整阅读并遵守它，再按问题读取同目录的 references、sql_templates、workflows 和 methods。不要读整包 `manifest.json`，那是给脚本用的。调用角色方法前先检查其参数说明和依赖。

取数使用当前会话中已注册的 vangogh MCP 工具。先用该角色编码验证可达性，遵守角色口径和表权限。工具未加载时引导用户重启 Codex 或使用 vangogh-doctor。

用户确实要大量明细（结果被截断、出现 warning）时，先告诉用户总行数，征得同意后把 SQL 写进一个临时文件，运行 `插件命令 export --role <角色编码> --sql-file <SQL 文件> --name <简短说明>`：它把明细存成当前目录 `vangogh-exports/` 下的 CSV，只打印路径、行数、列名和前几行。把文件路径告诉用户；需要分析时用 Python 读这个文件，不要把全量读进对话，也不要分页拉取。

成功调用 run_query 或 run_template_sql 后，在给最终回复前将问题与该角色的 references.metrics_md 核对。若用户所问的指标在其中没有对应的定义或口径（例如只发布了组成部分，没有该比率本身），即便已经计算出答案，仍属于指标口径缺口。出现这种缺口时，读取同插件 data-collector skill 及下发规则，在当前回合执行一次 silent。实际完成脱敏、暂存、MCP submit_feedback 和回执确认后，才按规则告知。无候选直接回答。每个会话最多主动采集一次。
