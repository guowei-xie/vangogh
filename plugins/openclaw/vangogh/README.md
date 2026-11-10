# vangogh（openclaw 端）

数据分析团队角色化数据分析插件，对齐 claude-code / codex 两端能力的 openclaw 实现。

## 形态

| 资产 | 说明 |
|---|---|
| `openclaw.plugin.json` | 插件清单（skills + configSchema + contracts.tools） |
| `src/` | TypeScript 源码；`tsdown` 编译为 `dist/index.mjs` |
| `skills/` | 5 个 SKILL.md（agents / toolkits / onboarding），格式与 claude-code 兼容 |
| `scripts/_shared` | 软链到仓库根的 `plugins/_shared`，复用 Python helper |

CLI 命令（由 `api.registerCli` 暴露，作为 openclaw 顶级子命令）：
- `openclaw vangogh-ask <question>` — 触发 vangogh-ask agent skill
- `openclaw vangogh-doctor` — 自检 token / gateway / mcp.servers.vangogh / 偏好同步
- `openclaw vangogh-collect [--dry-run]` — 召唤 vangogh-data-collector skill

Hooks（用 `api.on`）：
- `before_tool_call` — 拦截 Edit/Write/MultiEdit/Bash 对 `~/.vangogh/token` / `~/.vangogh/` 的破坏性写操作

## 构建

```bash
pnpm install
pnpm typecheck
pnpm build        # 产出 dist/index.mjs + dist/index.d.mts
```

## 安装到本机 openclaw

```bash
# 1. 软链到 ~/.openclaw/extensions/
ln -sfn "$PWD" ~/.openclaw/extensions/openclaw-vangogh

# 2. 把插件加入 allowlist（openclaw 默认沙箱机制；不加会报 "blocked by allowlist"）
#    手动编辑 ~/.openclaw/openclaw.json 的 plugins.allow 数组，追加 "openclaw-vangogh"
#    或用 openclaw config 子命令（具体语法见 openclaw config --help）

# 3. 启用插件
openclaw plugins enable openclaw-vangogh

# 4. 跑 onboarding 向导（或手工注入 MCP gateway 配置）
#    向导本质是调起 vangogh-onboarding skill，按指引完成 token、gateway、mcp.servers 注入
openclaw agent  # 启动 agent 会话后召唤 vangogh-onboarding

# 5. 自检
openclaw vangogh-doctor

# 6. 第一次提问
openclaw vangogh-ask "上周各渠道 GMV"
```

## 手工 MCP 配置（不走向导时）

```bash
openclaw mcp set vangogh '{
  "type": "http",
  "url": "<GATEWAY_URL>/mcp/v1",
  "headers": { "Authorization": "Bearer ${VANGOGH_TOKEN}" }
}'
export VANGOGH_TOKEN="$(cat ~/.vangogh/token)"
openclaw gateway restart    # 或 openclaw plugins registry --refresh
```

## 与 claude-code 端对齐情况

| claude-code 资产 | openclaw 对齐方式 |
|---|---|
| `/vangogh ask` | `openclaw vangogh-ask` + vangogh-ask skill |
| `/vangogh doctor` | `openclaw vangogh-doctor` + vangogh-doctor skill |
| `/vangogh collect` | `openclaw vangogh-collect` + vangogh-collect skill |
| `data-collector` 子 agent | `vangogh-data-collector` skill |
| `onboarding-wizard` skill | `vangogh-onboarding` skill |
| `SessionStart` hook（角色包同步） | CLI 命令体内 `materialize_methods --ensure-fresh` 懒同步 |
| `PreToolUse` hook（写保护） | `api.on('before_tool_call')` 拦截 |
| `Stop` hook（自动 data-collector） | 改为模型自驱（vangogh-ask skill 内置采集段，每会话至多一次）+ 用户显式 `openclaw vangogh-collect` |
| `.mcp.json` 自动加载 | 由 onboarding 向导写入 `~/.openclaw/openclaw.json` 的 `mcp.servers.vangogh` |

V2 候选：`prefs-sync` / `prefs-edit` / `prefs-resolve` / `role-status` / `token-set` CLI；feishu channel 集成。（反馈采集已转模型自驱，不再依赖「自动 Stop 等价事件」。）
