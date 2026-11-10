#!/usr/bin/env bash
# 服务器首次部署 / 滚动升级一键脚本。
# 流程：检查依赖 → 构建前端 SPA → 创建 venv 并安装 Python 包 → 提示后续部署步骤。
#
# 用法：
#   ./scripts/server_bootstrap.sh                # 首次部署：venv + 前端 + 依赖
#   ./scripts/server_bootstrap.sh --with-migrate # 同上 + 执行 alembic upgrade head
#   ./scripts/server_bootstrap.sh --with-plugins # 同上 + 打包客户端插件 / Skill 发布包
#   ./scripts/server_bootstrap.sh --skip-frontend  # 已有 dist/ 时跳过 npm 构建
#
# 注意：
#   1. 不会覆盖已存在的 deploy/config/config.ini，也不会安装进程托管（脚本末尾打印后续步骤提示）。
#   2. --with-plugins 依赖 [server].gateway_url（取自 deploy/config/config.ini，回落 config.dev.ini）；
#      也可用 VANGOGH_RELEASE_GATEWAY_URL 临时覆盖。
#   3. --with-plugins 会额外要求 pnpm（openclaw 端是 TS 源码包，需 pnpm ^10.x；前端 SPA 仍走 npm）。
set -euo pipefail

export LC_ALL=C
export LANG=C

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

WITH_MIGRATE=0
WITH_PLUGINS=0
SKIP_FRONTEND=0
for arg in "$@"; do
  case "$arg" in
    --with-migrate) WITH_MIGRATE=1 ;;
    --with-plugins) WITH_PLUGINS=1 ;;
    --skip-frontend) SKIP_FRONTEND=1 ;;
    -h|--help)
      sed -n '2,15p' "$0"
      exit 0
      ;;
    *)
      echo "未知参数：$arg" >&2
      exit 2
      ;;
  esac
done

log() { printf '\033[1;36m[bootstrap]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[bootstrap]\033[0m %s\n' "$*" >&2; }
die() { printf '\033[1;31m[bootstrap]\033[0m %s\n' "$*" >&2; exit 1; }

# ---------- 1. 依赖检查 ----------
log "工作目录：$REPO_ROOT"

command -v uv >/dev/null 2>&1 || die "未找到 uv，请先安装：curl -LsSf https://astral.sh/uv/install.sh | sh"

PYTHON_VER="$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo "none")"
case "$PYTHON_VER" in
  3.11|3.12|3.13|3.14) log "Python 版本：$PYTHON_VER" ;;
  *) die "需要 Python ≥ 3.11，当前：$PYTHON_VER" ;;
esac

if [[ "$SKIP_FRONTEND" -eq 0 ]]; then
  command -v node >/dev/null 2>&1 || die "未找到 node（前端构建需 Node.js 18+）；若已构建过 dist/ 可加 --skip-frontend"
  NODE_MAJOR="$(node -p 'process.versions.node.split(".")[0]')"
  if [[ "$NODE_MAJOR" -lt 18 ]]; then
    die "Node.js 版本 $NODE_MAJOR 过低，需 ≥ 18"
  fi
  log "Node.js 版本：$(node -v)"
  command -v npm >/dev/null 2>&1 || die "未找到 npm"
fi

# ---------- 2. 前端构建 ----------
WEB_DIR="$REPO_ROOT/src/vangogh/admin/web"
DIST_DIR="$WEB_DIR/dist"

if [[ "$SKIP_FRONTEND" -eq 1 ]]; then
  [[ -f "$DIST_DIR/index.html" ]] || die "--skip-frontend 但 $DIST_DIR/index.html 不存在，无法装 wheel"
  log "跳过前端构建（已检测到 dist/index.html）"
else
  log "构建前端 SPA：$WEB_DIR"
  cd "$WEB_DIR"
  if [[ -f package-lock.json ]]; then
    npm ci
  else
    warn "未找到 package-lock.json，使用 npm install（建议提交锁文件以保证可复现）"
    npm install
  fi
  npm run build
  [[ -f "$DIST_DIR/index.html" ]] || die "前端构建完成但未生成 $DIST_DIR/index.html"
  cd "$REPO_ROOT"
fi

# ---------- 3. Python venv + 安装 ----------
if [[ ! -d "$REPO_ROOT/.venv" ]]; then
  log "创建虚拟环境 .venv"
  uv venv
else
  log "复用已存在的 .venv"
fi

log "安装 Python 依赖（uv pip install -e .）"
uv pip install -e .

# ---------- 4. 可选：alembic migrate ----------
if [[ "$WITH_MIGRATE" -eq 1 ]]; then
  CONFIG_INI="$REPO_ROOT/deploy/config/config.ini"
  if [[ ! -f "$CONFIG_INI" ]]; then
    die "请求执行迁移，但 $CONFIG_INI 不存在；先 cp deploy/config/config.ini.example deploy/config/config.ini 并填写后再加 --with-migrate"
  fi
  log "执行 alembic upgrade head"
  "$REPO_ROOT/.venv/bin/alembic" -c "$REPO_ROOT/src/migrations/alembic.ini" upgrade head
fi

# ---------- 5. 可选：打包客户端插件 / Skill ----------
if [[ "$WITH_PLUGINS" -eq 1 ]]; then
  CONFIG_INI="$REPO_ROOT/deploy/config/config.ini"
  if [[ ! -f "$CONFIG_INI" && -z "${VANGOGH_RELEASE_GATEWAY_URL:-}" ]]; then
    die "请求打包插件，但 $CONFIG_INI 不存在且未设置 VANGOGH_RELEASE_GATEWAY_URL；先准备配置或临时导出 VANGOGH_RELEASE_GATEWAY_URL=https://your-gateway 再加 --with-plugins"
  fi
  # openclaw 端是 TS 源码包，构建必需 pnpm（^10.x），与前端 SPA 用的 npm 不互相替代
  if ! command -v pnpm >/dev/null 2>&1; then
    die "未找到 pnpm（openclaw 端打包必需，^10.x）。请先安装：npm install -g pnpm 或 https://pnpm.io/installation"
  fi
  log "打包客户端插件 / Skill 发布包（all，含 openclaw）"
  bash "$REPO_ROOT/scripts/build_plugin_release.sh" all
fi

# ---------- 6. 后续提示 ----------
cat <<'EOF'

[bootstrap] 完成 ✅

下一步（首次部署）：

  1) 准备配置文件（若尚未创建）：
       cp deploy/config/config.ini.example deploy/config/config.ini
       chmod 600 deploy/config/config.ini
       vim deploy/config/config.ini

  2) 执行数据库迁移（或重跑本脚本时加 --with-migrate）：
       .venv/bin/alembic -c src/migrations/alembic.ini upgrade head

  3) 打包客户端插件 / Skill（或重跑本脚本时加 --with-plugins）：
       bash scripts/build_plugin_release.sh all

  4) 用任意进程管理器（systemd / supervisor / 容器）常驻两个进程，工作目录为仓库根：
       .venv/bin/vangogh-gateway      # MCP 网关，默认 :8089
       .venv/bin/vangogh-admin        # 运营后台，默认 :8090

  5) 健康检查：
       curl -fsS http://127.0.0.1:8089/healthz
       curl -fsS http://127.0.0.1:8090/healthz

升级：拉新代码后重跑本脚本（加 --with-migrate --with-plugins），再重启上述两个进程。
EOF
