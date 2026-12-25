#!/bin/sh
# Codex invokes this helper itself. Do not display its stdout in a chat or shell log.
set -eu
LC_ALL=C
export LC_ALL
state="${VANGOGH_HOME:-"$HOME/.vangogh"}"
if [ "$#" -ne 1 ] || [ ! -r "$state/codex/gateway" ] || [ ! -r "$state/token" ]; then
    printf '%s\n' 'vangogh MCP 尚未配置，请运行安装器和 token-set。' >&2
    exit 1
fi
gateway="$(/bin/cat "$state/codex/gateway")"
if [ "$1" != "$gateway" ]; then
    printf '%s\n' 'vangogh MCP 网关配置已变化，请重新运行安装器。' >&2
    exit 1
fi
token="$(/bin/cat "$state/token")"
case "$token" in
    ''|*[!a-zA-Z0-9_-]*)
        printf '%s\n' 'vangogh token 格式不正确，请运行 token-set。' >&2
        exit 1
        ;;
esac
# 客户端标识（网关审计按它区分客户端和插件版本）：版本取自插件描述文件，读不到记 unknown
root="$(cd "$(dirname "$0")/.." && pwd)"
ver=""
for manifest in .codex-plugin/plugin.json; do
    if [ -r "$root/$manifest" ]; then
        ver="$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$root/$manifest" | head -n 1)"
        break
    fi
done
case "$ver" in
    ''|*[!a-zA-Z0-9.+-]*) ver=unknown ;;
esac
printf '{"Authorization":"Bearer %s","X-Vangogh-Client":"vangogh-codex/%s"}\n' "$token" "$ver"
