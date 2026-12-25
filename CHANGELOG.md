# Changelog

## 0.2.0 — 2026-12-25

### 不兼容变更

- **移除 openclaw 插件**，只维护 Claude Code 和 Codex。需要时可从 0.1.0 的 git 历史找回。
- **Codex 插件重写**：改为本地 marketplace 安装，斜杠命令换成技能（`vangogh-ask` / `vangogh-collect` / `vangogh-doctor` / `vangogh-manage`）。已安装 0.1.0 的用户需要按新的 `INSTALL.md` 重新安装。
- **MCP 网关下线 7 个运营工具**（素材池、提案池相关），改用后台 REST；个人偏好、角色包同步等工具不再向模型展示，只供插件脚本调用。
- **飞书卡片改为只通知**，不能再在卡片上直接审批，需要到后台处理。不再依赖飞书事件长连接。
- **Claude Code 需要 1.0.119 或更新**：token 改为连接时由 helper 现取，不再写进客户端配置。
- 错误体中的 `fix_command` 换成 `fix_by`（`model` / `user` / `ops`）。
- 个人偏好上限从 20 KiB 收紧为 1000 字；已有的超长内容仍可读取，但精简后才能再写入。
- 移除 PreToolUse 写保护钩子。

### 新增

- 本地业务库支持 MySQL 8.0：`[business_db] engine = mysql`。默认仍是 DuckDB，行为不变。
- `/vangogh:prefs-tune`：建立、梳理个人偏好，并从近期使用习惯挖掘偏好。
- 大量明细可导出为本地 CSV，不经过对话。
- 客户端插件版本落后时，在工具返回里提示更新（`[client_update]`）。
- 反馈可以「修正 / 补充后采纳」，素材保留修订版和提交人原稿。
- 绑定了角色包的运营，可以在本角色范围内走完提案合入、版本组装和发布。
- 审计中心支持从运营分析的调用数直接下钻、汇总和导出当前页。
- `[audit] log_sql`：记录实际执行的 SQL 原文，**默认关闭**。
- 远程数据源可以用 `dialect` 声明 SQL 方言。

### 改进

- 工具说明、报错和结果截断提示按模型使用场景重写；新增结果总大小和单元格长度上限。
- 限流改为令牌桶；客户端断开后，正在执行的查询会一并中断。
- 会话启动只注入简短的角色索引，与取数无关的会话不再受影响。
- 安装包下载后校验 sha256；完善 Windows 支持。
- 新的三环品牌图标。
- 修复角色包「发布时间」和运营分析「版本发布点」按 UTC 显示、比本地时间早 8 小时的问题；历史数据无需迁移。

### 升级步骤

1. 执行数据库迁移：`uv run alembic -c src/migrations/alembic.ini upgrade head`（新增 `0002_operator_perms`，给已绑定的角色运营补权限）。
2. 重新构建前端和插件包，重启网关与后台。
3. 已有配置无需改动即可继续使用 DuckDB。
4. 反馈采集代理 `data-collector` 的内容有更新。已有部署不会被自动覆盖，请在后台「全局 Agent」中用 `src/vangogh/admin/templates/data_collector_agent.md` 的内容发布新版本。
5. 通知 Codex 用户重新安装插件。

## 0.1.0 — Initial release

首个公开版本：MCP 网关 + 运营后台 + Claude Code / Codex / openclaw 客户端插件 + 运营 Skill，附虚构电商示范数据集与一键启动脚本。
