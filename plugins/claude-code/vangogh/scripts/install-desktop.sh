#!/usr/bin/env bash
# vangogh —— Claude Code 桌面 App 一键安装器（macOS / Linux）。
#
# 为什么单独有桌面安装器：桌面 App 从 Finder/Dock 启动时不继承交互 shell 环境，
# 插件 .mcp.json 里的 ${VANGOGH_GATEWAY_URL} / ${VANGOGH_TOKEN} 取不到值、MCP 注册失败。
# 本脚本在安装时把真实 URL + token 烘焙进已安装插件的 .mcp.json（具体值，不依赖环境变量）。
# 桌面 App 与 CLI 现走同一条统一安装流程（见 INSTALL.md），仅「重启」一步按客户端分叉。
#
# 用法：
#   bash install-desktop.sh [TOKEN]
#   VANGOGH_TOKEN=xxx bash install-desktop.sh
#   bash install-desktop.sh --gateway-url http://10.0.0.1:8089 --token xxx
#   bash install-desktop.sh --fresh          # 清掉历史残留后全新安装（会删 token/缓存）
#
# token 优先级：--token > 位置参数 > $VANGOGH_TOKEN > 既有 ~/.vangogh/token
# 全程不回显 token 内容。
set -uo pipefail

# 构建时由 build_plugin_release.sh 把 <gateway_url> 替换成真实地址；
# 源码树里保持占位符，dev 下必须用 --gateway-url / $VANGOGH_GATEWAY_URL 覆盖。
GATEWAY_URL_DEFAULT="<gateway_url>"

VANGOGH_HOME="${VANGOGH_HOME:-$HOME/.vangogh}"
PLUGIN_DIR="$VANGOGH_HOME/plugin"
GATEWAY_URL=""
TOKEN_ARG=""
FRESH=0

die() { printf '[install-desktop] [FAIL] %s\n' "$1" >&2; exit 1; }
info() { printf '[install-desktop] %s\n' "$1"; }

# --- 参数解析 ---
while [[ $# -gt 0 ]]; do
  case "$1" in
    --gateway-url) GATEWAY_URL="${2:-}"; shift 2;;
    --token)       TOKEN_ARG="${2:-}"; shift 2;;
    --fresh)       FRESH=1; shift;;
    -h|--help)
      sed -n '2,20p' "$0"; exit 0;;
    --*) die "未知参数：$1";;
    *)   TOKEN_ARG="$1"; shift;;
  esac
done

# --- 解析网关地址 ---
if [[ -z "$GATEWAY_URL" ]]; then
  GATEWAY_URL="${VANGOGH_GATEWAY_URL:-$GATEWAY_URL_DEFAULT}"
fi
# 守卫不能写死 <gateway_url> 字面量：build 的 subst_placeholders 会把它一并替换成真实地址，
# 守卫就会对真实网关误报。改为匹配任意残留的 <...> 占位符（真实 URL 不含尖括号）。
if [[ -z "$GATEWAY_URL" || "$GATEWAY_URL" == *"<"*">"* ]]; then
  die "网关地址未确定。请用 --gateway-url <url> 或设置 VANGOGH_GATEWAY_URL（dev 源码树未替换占位符时必需）。"
fi
# 规整：去尾斜杠、补 scheme
GATEWAY_URL="${GATEWAY_URL%/}"
[[ "$GATEWAY_URL" == *"://"* ]] || GATEWAY_URL="http://$GATEWAY_URL"

PYBIN="$(command -v python3 || command -v python || true)"
[[ -n "$PYBIN" ]] || die "未找到 python3（合并 settings.json / 烘焙 MCP 配置都依赖它）。"

# --- 1. 网关可达性 ---
info "检查网关可达性：$GATEWAY_URL/healthz"
curl -fsS --max-time 5 "$GATEWAY_URL/healthz" >/dev/null \
  || die "网关不可达：$GATEWAY_URL/healthz —— 请确认网络/VPN、地址或服务端 /healthz。"
info "[OK] 网关可达"

# --- 2. token ---
mkdir -p "$VANGOGH_HOME"
if [[ "$FRESH" -eq 1 ]]; then
  info "--fresh：清除历史残留 $VANGOGH_HOME（含 token / 缓存）"
  rm -rf "$VANGOGH_HOME"
  mkdir -p "$VANGOGH_HOME"
fi
TOKEN="$TOKEN_ARG"
[[ -z "$TOKEN" ]] && TOKEN="${VANGOGH_TOKEN:-}"
if [[ -z "$TOKEN" && -r "$VANGOGH_HOME/token" ]]; then
  TOKEN="$(cat "$VANGOGH_HOME/token")"
  info "复用既有 token（~/.vangogh/token）"
fi
[[ -n "$TOKEN" ]] || die "缺少 token。请用 bash install-desktop.sh <token> 或 VANGOGH_TOKEN=xxx 传入（向管理员申请）。"
printf '%s' "$TOKEN" > "$VANGOGH_HOME/token"
chmod 600 "$VANGOGH_HOME/token"
info "[OK] token 已写入 ~/.vangogh/token（权限 600，不回显内容）"

# --- 3. 下载并解压插件 ---
info "下载并解压插件 → $PLUGIN_DIR"
mkdir -p "$PLUGIN_DIR"
curl -fsSL "$GATEWAY_URL/download/claude-plugin/vangogh-plugin-latest.tar.gz" \
  | tar -xz --strip-components=1 -C "$PLUGIN_DIR" \
  || die "插件下载/解压失败：$GATEWAY_URL/download/claude-plugin/vangogh-plugin-latest.tar.gz"
# 健全性检查
for f in plugin.json .claude-plugin/marketplace.json .mcp.json defaults/preferences.md \
         scripts/render_mcp_config.py scripts/bootstrap.sh; do
  [[ -e "$PLUGIN_DIR/$f" ]] || die "解压不完整，缺 $f —— 请检查归档与网关。"
done
info "[OK] 插件已解压且文件齐全"
chmod +x "$PLUGIN_DIR"/hooks/*.sh "$PLUGIN_DIR"/scripts/*.sh 2>/dev/null || true

# --- 4. 写运行环境（供 hooks / bootstrap 自取；桌面 MCP 不靠它，靠烘焙具体值） ---
cat > "$VANGOGH_HOME/env" <<EOF
export VANGOGH_GATEWAY_URL="$GATEWAY_URL"
export VANGOGH_HOME="$HOME/.vangogh"
export VANGOGH_TOKEN="\$(cat "\$HOME/.vangogh/token" 2>/dev/null || echo "")"
EOF
chmod 600 "$VANGOGH_HOME/env"
info "[OK] 已写 ~/.vangogh/env（权限 600）"

# --- 5. 合并 ~/.claude/settings.json（启用插件 + 登记本地目录 marketplace） ---
SETTINGS="$HOME/.claude/settings.json"
mkdir -p "$HOME/.claude"
if [[ -f "$SETTINGS" ]]; then cp "$SETTINGS" "$SETTINGS.bak.$(date +%Y%m%d%H%M%S)" 2>/dev/null || true; fi
# 登记动作（启用键 + 本地 marketplace 形态）由 render_mcp_config.py 统一持有，两端安装器共用。
"$PYBIN" "$PLUGIN_DIR/scripts/render_mcp_config.py" --target enable-plugin \
  --settings-path "$SETTINGS" --plugin-dir "$PLUGIN_DIR" \
  || die "登记插件到 settings.json 失败"
info "[OK] settings.json 已启用插件并登记本地 marketplace（vangogh-internal）"

# --- 6. 烘焙具体 MCP 配置（桌面端关键步骤） ---
info "把真实 URL + token 烘焙进 $PLUGIN_DIR/.mcp.json"
VANGOGH_HOME="$VANGOGH_HOME" "$PYBIN" "$PLUGIN_DIR/scripts/render_mcp_config.py" \
  --target plugin --gateway-url "$GATEWAY_URL" \
  --token-file "$VANGOGH_HOME/token" --plugin-dir "$PLUGIN_DIR" \
  || die "烘焙 MCP 配置失败"

# --- 7. 预热缓存 ---
info "预热角色包缓存（bootstrap）"
bash "$PLUGIN_DIR/scripts/bootstrap.sh"
BOOT_RC=$?
case "$BOOT_RC" in
  0) info "[OK] bootstrap 成功";;
  2) info "[WARN] bootstrap 部分角色拉取失败，重启后 SessionStart 会自动重试";;
  *) info "[WARN] bootstrap 退出码 $BOOT_RC（token/gateway 配置问题，可重跑）";;
esac

# --- 收尾指引 ---
cat <<EOF

============================================================
[install-desktop] 安装步骤已完成。请按下面收尾：

1) 完整重启 Claude Code（按你的客户端方式，两端的 hooks / MCP / commands 都只在重启后加载）：
   · 桌面 App（从图标/Dock/开始菜单启动）：完全退出 App（Cmd-Q / 进程退出，不是关窗口），再重新打开。
   · 终端 CLI（终端里运行 claude）：完整退出后在任意终端重新运行 claude 即可（.mcp.json 已烘焙，无需 source env）。

2) 重启后在 Claude Code 里执行：
     /vangogh doctor
     /vangogh role status

3) 验收要点：
   - /mcp 里 vangogh 的 URL 应为真实 $GATEWAY_URL/mcp/v1（不是 \${...} 字面量），Auth ✓。
   - claude plugin details vangogh 应显示 Hooks 2（SessionStart / PreToolUse）。
   - /vangogh doctor 阻塞项全部 OK。

如换过 token：重跑 /vangogh token-set <new>（会自动重烘焙 MCP 配置），再重启桌面 App。
============================================================
EOF
info "done"
