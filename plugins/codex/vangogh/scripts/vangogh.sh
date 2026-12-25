#!/bin/sh
set -eu

plugin_scripts="$(CDPATH= cd -- "${0%/*}" && pwd)"
vangogh_state="${VANGOGH_HOME:-"$HOME/.vangogh"}"
interpreter="${VANGOGH_PYTHON:-}"
if [ -z "$interpreter" ] && [ -r "$vangogh_state/codex/python" ]; then
    IFS= read -r interpreter < "$vangogh_state/codex/python" || true
fi
if [ -n "$interpreter" ] && [ ! -x "$interpreter" ]; then
    interpreter=""
fi
if [ -z "$interpreter" ]; then
    interpreter="$(command -v python3 || true)"
fi
if [ -z "$interpreter" ] || ! "$interpreter" -c 'import sys; raise SystemExit(sys.version_info < (3, 9))' 2>/dev/null; then
    if [ "${1:-}" = session-sync ]; then
        exit 0
    fi
    if [ "${1:-}" = session-start ]; then
        printf '%s\n' '{"systemMessage":"vangogh 本地脚本暂不可用。请运行 vangogh-doctor 检查 Python。"}'
        exit 0
    fi
    printf '%s\n' 'vangogh 本地脚本暂不可用。请运行 vangogh-doctor 检查 Python。' >&2
    exit 1
fi
exec "$interpreter" "$plugin_scripts/vangogh_codex.py" "$@"
