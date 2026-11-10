# vangogh Codex 插件

公司数据分析团队内部 Codex 插件壳，详细设计见 [`../../../docs/PRD.md`](../../../docs/PRD.md)。

## 能力

- 通过 `.mcp.json` 接入 vangogh MCP 网关。
- 通过 `SessionStart` hook 同步角色包缓存，并把角色说明、用户偏好注入为 Codex additional context。
- 通过 `PreToolUse` hook 保护 `~/.vangogh/token`、`preferences.md` 和 `cache/`。
- 反馈采集改为模型自驱（in-band，每会话至多一次）：本轮使用过 vangogh MCP 数据工具且发现可沉淀经验时，模型在给出结论后主动提议整理 data-collector 候选；`/vangogh ask` 结束前的 `collection_hint` 兜底与手动 `/vangogh collect` 仍可触发。已无 Stop hook。
- 通过 Codex 斜杠命令显式调用插件问答、反馈收集或执行客户端自检。

## 安装

见 [`CODEX_INSTALL.md`](./CODEX_INSTALL.md)。

## 可用命令

| 命令 | 作用 |
|------|------|
| `/vangogh ask [--roles role1,role2] <question>` | 显式使用 vangogh 插件完成一次问答，可选限定本次角色范围 |
| `/vangogh collect` | 显式触发 data-collector 反馈收集；无本会话取数素材时中止 |
| `/vangogh doctor` | 检查 Codex 插件安装、环境变量、token、网关、角色缓存和 data-collector 链路 |

在 composer 输入 `/vangogh`、`/数据分析团队` 或 `+vangogh` 搜索插件时，常用入口是 `ask` / `collect` / `doctor`。业务提问优先选择 `调用 ask` / `/vangogh ask`；需要整理本轮反馈时选择 `/vangogh collect`；只有安装、token、gateway 或缓存问题才选择 `doctor` 或新手引导。

当 Codex 会话未暴露 vangogh MCP namespace 时，`/vangogh ask` 会要求使用 `scripts/gateway_tool.py` 作为受控 HTTP fallback。helper 成功调用 `run_query`、`run_template_sql`、`describe_table` 或 `list_tables` 后，会写入 `.codex/vangogh/used-data-tool.jsonl` 脱敏 marker，供 `collection_hint.py` 与 `/vangogh collect` 稳定识别素材；是否提示整理再由 scorer 判断。

## 环境变量

| 变量 | 必填 | 说明 |
|------|------|------|
| `VANGOGH_GATEWAY_URL` | 是 | MCP 网关基址，如 `https://vangogh-gateway.corp` |
| `VANGOGH_TOKEN` | 是 | Codex MCP server 通过此变量注入认证头 |
| `VANGOGH_HOME` | 否 | 本地状态目录，默认 `~/.vangogh` |
| `VANGOGH_DATA_COLLECTOR_MODE` | 否 | `collection_hint` 在 `/vangogh ask` 命令路径内的打分模式，`quiet`/`balanced`/`eager`，默认 `balanced` |

## 本地状态

- `~/.vangogh/token`：token 文件，权限应为 `600`。
- `~/.vangogh/cache/`：角色包和 data-collector 缓存。
- `~/.vangogh/preferences.md`：用户私有偏好，插件不会覆盖已有文件。
