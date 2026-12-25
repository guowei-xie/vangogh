#!/bin/sh
# vangogh Codex 插件一键安装 / 更新（macOS、Linux）。用法：
#   sh -c "$(curl -fsSL <gateway_url>/download/codex-plugin/install-codex.sh)"
# 用 sh -c 而不是管道：这样 token 隐藏输入时还连着终端。
# 本脚本只找 Python、下载 codex_setup.py；下载、校验、解压、安装都由它完成。
set -eu

gateway="${VANGOGH_GATEWAY_URL:-<gateway_url>}"
case "${gateway}" in
    ''|*'<'*'>'*)
        printf '%s\n' '[vangogh] 网关地址未确定：请设置 VANGOGH_GATEWAY_URL 后重试。' >&2
        exit 1
        ;;
esac
if [ -z "${VANGOGH_CODEX:-}" ] && ! command -v codex >/dev/null 2>&1; then
    printf '%s\n' '[vangogh] 没找到 codex 命令：请先安装 Codex CLI，并确认它在 PATH 上。' >&2
    exit 1
fi
python=""
for candidate in python3 python; do
    if command -v "${candidate}" >/dev/null 2>&1 \
        && "${candidate}" -c 'import sys; raise SystemExit(sys.version_info < (3, 9))' 2>/dev/null; then
        python="$(command -v "${candidate}")"
        break
    fi
done
if [ -z "${python}" ]; then
    printf '%s\n' '[vangogh] 需要 Python 3.9 或更新版本，请先安装。' >&2
    exit 1
fi
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT INT TERM
curl -fsSL --max-time 60 "${gateway}/download/codex-plugin/codex_setup.py" -o "${work}/codex_setup.py"
"${python}" -I "${work}/codex_setup.py" --gateway "${gateway}" "$@"
