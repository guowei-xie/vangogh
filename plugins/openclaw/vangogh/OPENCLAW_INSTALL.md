# OpenClaw 客户端插件安装配置说明

本文档用于在用户本机安装 `vangogh` OpenClaw 端插件并完成自检。

> **形态差异**：OpenClaw 插件与前三端不同，是 TS/Node 源码包，**归档内已包含 `dist/index.mjs` 预编译产物**（构建时由网关侧 pnpm 完成），用户机器无需 Node/pnpm。MCP 网关地址通过 `openclaw mcp set` 写入用户 `~/.openclaw/openclaw.json`，不再像 claude-code 那样依赖插件目录里的 `.mcp.json` 自动加载。

## Agent 执行约束

- 不要提交、上传、打印用户的 `VANGOGH_TOKEN`。
- 不要改动服务端代码或数据库配置；本任务只处理客户端插件安装。
- 修改 `~/.openclaw/openclaw.json` 前必须先备份（`cp -a ~/.openclaw/openclaw.json ~/.openclaw/openclaw.json.bak.$(date +%s)`），并用 Python/`jq` 做 JSON 合并，不要手工编辑。
- token 优先由用户手动写入本机文件，不要要求用户把 token 写进聊天记录。

## 前置确认

### 确认 1：openclaw CLI 已安装

```bash
command -v openclaw >/dev/null 2>&1 && openclaw --version || { echo "未找到 openclaw CLI"; exit 1; }
```

需要 OpenClaw 2026.5.7 及以上。

### 确认 2：MCP 网关地址

发布包已内置 MCP 网关地址：`<gateway_url>`。先验连通：

```bash
curl -fsS --max-time 5 "<gateway_url>/healthz"
```

不可达则停止，让用户/维护方确认网络与发布配置。

### 确认 3：vangogh token

让用户在聊天中回复 token；**agent 不得在任何输出中打印 token 内容**。完成安装后建议用户在服务端轮换该 token。

## 下载并解包

```bash
mkdir -p ~/.vangogh/openclaw-plugin
curl -fsSL "<gateway_url>/download/openclaw-plugin/vangogh-openclaw-plugin-latest.tar.gz" \
  | tar -xz --strip-components=1 -C ~/.vangogh/openclaw-plugin
```

升级已有安装时也使用同一命令。

健全性检查（任一失败即停止）：

```bash
test -f ~/.vangogh/openclaw-plugin/openclaw.plugin.json \
  && test -f ~/.vangogh/openclaw-plugin/dist/index.mjs \
  && test -f ~/.vangogh/openclaw-plugin/skills/agents/vangogh-ask/SKILL.md \
  && test -f ~/.vangogh/openclaw-plugin/skills/onboarding/vangogh-onboarding/SKILL.md \
  && test -d ~/.vangogh/openclaw-plugin/scripts/_shared \
  && echo OK || echo "解包失败，请检查 <gateway_url> 和归档是否正确"
```

> 注意：归档里 `dist/index.mjs` 是发布机预编译产物。本机无需再跑 `pnpm install` / `pnpm build`，也无需 `tsdown`。

## 注册到 openclaw extensions

把插件目录链接到 OpenClaw 的扩展目录：

```bash
mkdir -p ~/.openclaw/extensions
ln -sfn ~/.vangogh/openclaw-plugin ~/.openclaw/extensions/openclaw-vangogh
```

## 写入 `~/.openclaw/openclaw.json`

OpenClaw 用 `plugins.allow` 做沙箱白名单，用 `mcp.servers` 注册 MCP，用 `plugins.entries` 启用插件并写参数。用 Python 安全合并：

```bash
cp -a ~/.openclaw/openclaw.json ~/.openclaw/openclaw.json.bak.$(date +%s)

python3 - <<'PY'
import json, os
from pathlib import Path

path = Path.home() / ".openclaw" / "openclaw.json"
cfg = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

# 1. allowlist
plugins = cfg.setdefault("plugins", {})
allow = plugins.setdefault("allow", [])
if "openclaw-vangogh" not in allow:
    allow.append("openclaw-vangogh")

# 2. plugin entry：启用 + 注入 gateway URL / token 路径
entries = plugins.setdefault("entries", {})
entries["openclaw-vangogh"] = {
    "enabled": True,
    "config": {
        "gatewayUrl": "<gateway_url>",
        "tokenPath": "~/.vangogh/token",
        "stateDir": "~/.vangogh",
    },
}

# 3. MCP server：远端 HTTP 网关 + Bearer token
mcp = cfg.setdefault("mcp", {})
servers = mcp.setdefault("servers", {})
servers["vangogh"] = {
    "type": "http",
    "url": "<gateway_url>/mcp/v1",
    "headers": {"Authorization": "Bearer ${VANGOGH_TOKEN}"},
}

path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print("openclaw.json updated")
PY
```

> 也可用 `openclaw config set` / `openclaw mcp set vangogh '<json>'`，但当前 CLI 对嵌套字段的支持有限，Python 合并最稳。

## 配置 token

```bash
umask 077
mkdir -p ~/.vangogh
printf '%s' '<token>' > ~/.vangogh/token
chmod 600 ~/.vangogh/token
```

让 token 暴露给 MCP 子进程：

```bash
cat > ~/.vangogh/env <<'EOF'
export VANGOGH_TOKEN="$(cat "$HOME/.vangogh/token" 2>/dev/null || echo "")"
export VANGOGH_GATEWAY_URL="<gateway_url>"
EOF
chmod 600 ~/.vangogh/env
```

经用户确认后把下面一行追加到 shell 启动文件（保留备份再追加）：

```bash
[ -r "$HOME/.vangogh/env" ] && source "$HOME/.vangogh/env"
```

新 shell 中 `echo "$VANGOGH_TOKEN" | head -c 6 && echo "…"` 仅作长度校验，**不要 echo 完整 token**。

## 启用插件

```bash
openclaw plugins registry --refresh
openclaw plugins enable openclaw-vangogh
openclaw plugins list | grep -A1 openclaw-vangogh
```

期望看到 `enabled` 状态。

## 预热缓存（角色包同步）

```bash
PYTHONPATH=~/.vangogh/openclaw-plugin/scripts/_shared \
  python3 -m materialize_methods --ensure-fresh
```

也可直接跑一次 `openclaw vangogh-ask "ping"`，命令内置同样的同步逻辑。

## 自检

```bash
openclaw vangogh-doctor
```

预期全部 `[OK]`：

- `token`：`~/.vangogh/token` 存在
- `state-dir`：`~/.vangogh` 已初始化
- `gateway-url`：`plugins.entries.openclaw-vangogh.config.gatewayUrl` 已配置
- `mcp-config`：`mcp.servers.vangogh` 已注册
- `prefs-sync`：同步状态可读

任意 `[!!]` 项请反馈给用户，按 doctor 输出的修复建议处理。

## 使用与日常操作

- 业务提问：`openclaw vangogh-ask "<question>"`（或在 agent 会话中召唤 `vangogh-ask` skill）
- 整理反馈：模型在分析后可自驱提议（in-band，每会话至多一次，由 vangogh-ask skill 内置采集段驱动）；也可显式 `openclaw vangogh-collect [--dry-run]` 手动触发。openclaw 端无 Stop hook。
- 首次配置 / 故障排查：在 agent 会话中召唤 `vangogh-onboarding` skill

## 升级

```bash
curl -fsSL "<gateway_url>/download/openclaw-plugin/vangogh-openclaw-plugin-latest.tar.gz" \
  | tar -xz --strip-components=1 -C ~/.vangogh/openclaw-plugin
openclaw plugins registry --refresh
```

如配置 schema 有变更，重新跑一次"写入 openclaw.json"段的 Python 合并即可（带备份）。

## 卸载

```bash
openclaw plugins disable openclaw-vangogh
rm ~/.openclaw/extensions/openclaw-vangogh
rm -rf ~/.vangogh/openclaw-plugin
```

`~/.vangogh/token` 与偏好缓存保留；如确需清理，单独 `rm ~/.vangogh/token` 并轮换服务端 token。

## 验收标准

- `openclaw plugins list` 显示 `openclaw-vangogh` 为 `enabled`
- `openclaw vangogh-doctor` 全部 `[OK]`
- `~/.openclaw/openclaw.json` 含 `plugins.allow` 中的 `openclaw-vangogh`、`plugins.entries.openclaw-vangogh.enabled: true`、`mcp.servers.vangogh`
- `~/.vangogh/token` 权限 `600`
- 在 agent 会话中跑一次真实业务问题，能正常拿到 MCP 工具结果
