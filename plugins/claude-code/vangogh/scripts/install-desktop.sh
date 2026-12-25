#!/usr/bin/env bash
# vangogh —— Claude Code 桌面 App 一键安装器（macOS / Linux）。
#
# 桌面 App 与 CLI 走同一条安装流程（见 INSTALL.md），仅「重启」一步按客户端分叉。
# MCP 连接配置只含网关地址（发布包已写好；--gateway-url 换地址时这里改写）；token 存在
# ~/.vangogh/token，由 headersHelper 每次连接时现取，不写进任何配置文件。
#
# 用法：
#   bash install-desktop.sh [TOKEN]
#   VANGOGH_TOKEN=xxx bash install-desktop.sh
#   bash install-desktop.sh --gateway-url https://gw.example.com --token xxx
#   bash install-desktop.sh --fresh          # 清掉 Claude Code 版的插件与缓存后重装
#                                            # （保留 token、个人偏好、Codex 版的东西）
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
TOKEN_FROM_FLAG=0
FRESH=0

die() { printf '[install-desktop] [FAIL] %s\n' "$1" >&2; exit 1; }
info() { printf '[install-desktop] %s\n' "$1"; }

# --- 参数解析 ---
while [[ $# -gt 0 ]]; do
  case "$1" in
    # 先判参数个数：只剩选项本身时 shift 2 会失败且不移位，循环永远出不去。
    --gateway-url) [[ $# -ge 2 ]] || die "--gateway-url 后面缺少网关地址"; GATEWAY_URL="$2"; shift 2;;
    --token)       [[ $# -ge 2 ]] || die "--token 后面缺少 token"; TOKEN_ARG="$2"; TOKEN_FROM_FLAG=1; shift 2;;
    --fresh)       FRESH=1; shift;;
    -h|--help)
      sed -n '2,18p' "$0"; exit 0;;
    --*) die "未知参数：$1";;
    *)   (( TOKEN_FROM_FLAG )) || TOKEN_ARG="$1"; shift;;   # --token 优先于位置参数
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
case "$GATEWAY_URL" in
  https://*|http://localhost*|http://127.0.0.1*) ;;
  *) info "[WARN] 网关地址不是 https（${GATEWAY_URL}）：插件能装，但自动更新只走 https，不会生效。" ;;
esac

# Claude Code 版本：连接时现取 token 依赖 headersHelper，需要 1.0.119 以上。检测不到不拦。
if command -v claude >/dev/null 2>&1; then
  CC_VER="$(claude --version 2>/dev/null | grep -Eo '[0-9]+\.[0-9]+\.[0-9]+' | head -n1)"
  if [[ -n "$CC_VER" ]] && ! printf '%s\n%s\n' "1.0.119" "$CC_VER" | sort -V -C 2>/dev/null; then
    info "[WARN] Claude Code 版本 $CC_VER 低于 1.0.119，vangogh 连不上：请先升级 Claude Code（claude update）。"
  fi
fi

PYBIN="$(command -v python3 || command -v python || true)"
[[ -n "$PYBIN" ]] || die "未找到 python3（合并 settings.json / 写 MCP 配置都依赖它）。"

# --- 1. 网关可达性 ---
info "检查网关可达性：$GATEWAY_URL/healthz"
curl -fsS --max-time 5 "$GATEWAY_URL/healthz" >/dev/null \
  || die "网关不可达：$GATEWAY_URL/healthz —— 请确认网络/VPN、地址或服务端 /healthz。"
info "[OK] 网关可达"

# --- 2. token（先确定拿得到，再动任何东西）---
TOKEN="$TOKEN_ARG"
[[ -z "$TOKEN" ]] && TOKEN="${VANGOGH_TOKEN:-}"
if [[ -z "$TOKEN" && -r "$VANGOGH_HOME/token" ]]; then
  TOKEN="$(cat "$VANGOGH_HOME/token")"
  info "复用既有 token（~/.vangogh/token）"
fi
[[ -n "$TOKEN" ]] || die "缺少 token。请用 bash install-desktop.sh <token> 或 VANGOGH_TOKEN=xxx 传入（向管理员申请）。"
mkdir -p "$VANGOGH_HOME"
if [[ "$FRESH" -eq 1 ]]; then
  # 只删 Claude Code 版自己的东西；token、个人偏好、Codex 版（codex/、cache/codex/）都保留
  info "--fresh：清除 Claude Code 版的插件、缓存与待更新包（保留 token / 个人偏好 / Codex 版）"
  rm -rf "$PLUGIN_DIR" "$PLUGIN_DIR.prev" "$VANGOGH_HOME/.staging" "$VANGOGH_HOME/env"
  if [[ -d "$VANGOGH_HOME/cache" ]]; then
    find "$VANGOGH_HOME/cache" -mindepth 1 -maxdepth 1 ! -name codex -exec rm -rf {} + 2>/dev/null || true
  fi
fi
printf '%s' "$TOKEN" > "$VANGOGH_HOME/token"
chmod 600 "$VANGOGH_HOME/token"
info "[OK] token 已写入 ~/.vangogh/token（权限 600，不回显内容）"

# --- 3. 下载、校验并解压插件 ---
info "下载插件并校验 sha256"
DL_DIR="$(mktemp -d)"
trap 'rm -rf "$DL_DIR"' EXIT
TAR_URL="$GATEWAY_URL/download/claude-plugin/vangogh-plugin-latest.tar.gz"
curl -fsSL --max-time 300 -o "$DL_DIR/plugin.tar.gz" "$TAR_URL" || die "插件下载失败：$TAR_URL"
EXPECTED_SHA="$(curl -fsSL --max-time 10 "$GATEWAY_URL/download/claude-plugin/plugin-version.json" 2>/dev/null \
  | "$PYBIN" -c 'import json,sys; print(json.load(sys.stdin).get("sha256",""))' 2>/dev/null)"
[[ -n "$EXPECTED_SHA" ]] || die "拿不到服务端的 sha256（plugin-version.json），为防安装包被篡改，停止安装。"
ACTUAL_SHA="$("$PYBIN" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$DL_DIR/plugin.tar.gz")"
[[ "$ACTUAL_SHA" == "$EXPECTED_SHA" ]] || die "安装包校验失败（sha256 不符），停止安装。请稍后重试或联系运营。"
info "[OK] 安装包校验通过"
mkdir -p "$PLUGIN_DIR"
tar -xzf "$DL_DIR/plugin.tar.gz" --strip-components=1 -C "$PLUGIN_DIR" || die "插件解压失败"
# 健全性检查
for f in .claude-plugin/plugin.json .claude-plugin/marketplace.json .mcp.json defaults/preferences.md \
         scripts/render_mcp_config.py scripts/mcp_headers.sh scripts/bootstrap.sh; do
  [[ -e "$PLUGIN_DIR/$f" ]] || die "解压不完整，缺 $f —— 请检查归档与网关。"
done
info "[OK] 插件已解压且文件齐全"
# 覆盖安装后，之前为旧版本下载好的待生效更新包已经对不上，清掉，免得下次启动被换回旧版。
rm -f "$VANGOGH_HOME/.staging/claude.ready.json" 2>/dev/null || true
chmod +x "$PLUGIN_DIR"/hooks/*.sh "$PLUGIN_DIR"/scripts/*.sh 2>/dev/null || true

# --- 4. 写运行环境（供 hooks / bootstrap 自取网关地址；token 不进这里） ---
cat > "$VANGOGH_HOME/env" <<EOF
export VANGOGH_GATEWAY_URL="$GATEWAY_URL"
export VANGOGH_HOME="$HOME/.vangogh"
EOF
chmod 600 "$VANGOGH_HOME/env"
info "[OK] 已写 ~/.vangogh/env（权限 600）"

# --- 5. 合并 ~/.claude/settings.json（启用插件 + 登记本地目录 marketplace） ---
SETTINGS="$HOME/.claude/settings.json"
mkdir -p "$HOME/.claude"
# 旧版走降级位时把明文 token 写进过 settings.json：先清掉（连带旧备份里的抹成 ***），
# 这样下面留的备份里也不会再带 token。
"$PYBIN" "$PLUGIN_DIR/scripts/render_mcp_config.py" --target cleanup-legacy-token --settings-path "$SETTINGS" || true
: > "$VANGOGH_HOME/.done-token-cleanup-v1"
if [[ -f "$SETTINGS" ]]; then cp "$SETTINGS" "$SETTINGS.bak.$(date +%Y%m%d%H%M%S)" 2>/dev/null || true; fi
# 登记动作（启用键 + 本地 marketplace 形态）由 render_mcp_config.py 统一持有，两端安装器共用。
"$PYBIN" "$PLUGIN_DIR/scripts/render_mcp_config.py" --target enable-plugin \
  --settings-path "$SETTINGS" --plugin-dir "$PLUGIN_DIR" \
  || die "登记插件到 settings.json 失败"
info "[OK] settings.json 已启用插件并登记本地 marketplace（vangogh-internal）"

# --- 6. 写 MCP 连接地址（token 不写，连接时由 headersHelper 现取） ---
info "把网关地址写进 $PLUGIN_DIR/.mcp.json"
VANGOGH_HOME="$VANGOGH_HOME" "$PYBIN" "$PLUGIN_DIR/scripts/render_mcp_config.py" \
  --target plugin --gateway-url "$GATEWAY_URL" --plugin-dir "$PLUGIN_DIR" \
  || die "写 MCP 连接配置失败"

# --- 7. 预热缓存 ---
info "预热角色包缓存（bootstrap）"
bash "$PLUGIN_DIR/scripts/bootstrap.sh"
BOOT_RC=$?
case "$BOOT_RC" in
  0) info "[OK] bootstrap 成功";;
  2) info "[WARN] bootstrap 部分角色拉取失败，重启后 SessionStart 会自动重试";;
  *) info "[WARN] bootstrap 退出码 ${BOOT_RC}（token/gateway 配置问题，可重跑）";;
esac

# --- 收尾指引 ---
cat <<EOF

============================================================
[install-desktop] 安装步骤已完成。请按下面收尾：

1) 完整重启 Claude Code（按你的客户端方式，两端的 hooks / MCP / commands 都只在重启后加载）：
   · 桌面 App（从图标/Dock/开始菜单启动）：完全退出 App（Cmd-Q / 进程退出，不是关窗口），再重新打开。
   · 终端 CLI（终端里运行 claude）：完整退出后在任意终端重新运行 claude 即可（无需 source env）。

2) 重启后在 Claude Code 里执行：
     /vangogh:doctor
     /vangogh:role-status

3) 验收要点：
   - /mcp 里 vangogh 的 URL 应为真实 $GATEWAY_URL/mcp/v1（不是 \${...} 字面量），Auth ✓。
   - claude plugin details vangogh 应显示 Hooks 1（SessionStart）。
   - /vangogh:doctor 阻塞项全部 OK。

如换过 token：运行 /vangogh:token-set <new> 即可，下一次连接自动换用，不用重启。
============================================================
EOF
info "done"
