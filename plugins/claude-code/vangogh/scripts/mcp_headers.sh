#!/bin/sh
# Claude Code 每次连接 vangogh MCP 时运行本脚本（.mcp.json 的 headersHelper），
# 从 ~/.vangogh/token 现取 token 拼成请求头。token 因此不落在任何配置文件里，
# 换 token 后下一次连接立即生效，不用重启。
# 注意：Claude Code 会剥掉名字含 TOKEN / KEY / AUTH 等字样的环境变量，所以只能读文件。
# stdout 是请求头 JSON，不要在聊天或日志里展示。
set -eu
LC_ALL=C
export LC_ALL
state="${VANGOGH_HOME:-"$HOME/.vangogh"}"
if [ ! -r "$state/token" ]; then
    printf '%s\n' 'vangogh 未配置 token：请运行 /vangogh:token-set <token>。' >&2
    exit 1
fi
token="$(tr -d '\r\n' < "$state/token")"
case "$token" in
    ''|*[!a-zA-Z0-9_.-]*)
        printf '%s\n' 'vangogh token 格式不正确：请运行 /vangogh:token-set <token> 重新写入。' >&2
        exit 1
        ;;
esac
# 客户端标识（网关审计按它区分客户端和插件版本）：版本取自插件描述文件，读不到记 unknown
root="$(cd "$(dirname "$0")/.." && pwd)"
ver=""
for manifest in .claude-plugin/plugin.json plugin.json; do
    if [ -r "$root/$manifest" ]; then
        ver="$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$root/$manifest" | head -n 1)"
        break
    fi
done
case "$ver" in
    ''|*[!a-zA-Z0-9.+-]*) ver=unknown ;;
esac
printf '{"Authorization":"Bearer %s","X-Vangogh-Client":"vangogh-claude-code/%s"}\n' "$token" "$ver"
