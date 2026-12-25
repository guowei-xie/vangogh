#!/usr/bin/env bash
# 插件斜杠命令的统一入口：commands/*.md 只有一行预执行
#   !`bash "${CLAUDE_PLUGIN_ROOT}/scripts/commands/run.sh" <命令名> [参数]`
# allowed-tools 也只放行这一个脚本。
#
# 为什么不把脚本写在 .md 里：Claude Code 只执行行内 !`…` 或 ```! 代码块；普通 ```bash
# 代码块不会自动执行，以前 9 个命令的检查脚本全靠模型「看着办」去跑。
#
# 约定：本脚本永远 exit 0——预执行命令失败会中止整个命令，用户只会看到一句报错。
# 失败要以 [FAIL] 开头的文字打印出来，交给命令正文里的说明处理。
set +e

NAME="${1:-}"
shift 2>/dev/null || true
CMD_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
PLUGIN_ROOT="$(cd "$CMD_DIR/../.." && pwd)"
SHARED_DIR=""
for cand in "$PLUGIN_ROOT/scripts/_shared" "$PLUGIN_ROOT/../../_shared"; do
  [ -f "$cand/vangogh_config.py" ] && SHARED_DIR="$(cd "$cand" && pwd)" && break
done

# Windows 编码兼容层（mac/linux no-op）。__VANGOGH_COMPAT_LOADED 是注入标记，勿删。
__VANGOGH_COMPAT_LOADED=1
[ -n "$SHARED_DIR" ] && [ -r "$SHARED_DIR/windows_compat.sh" ] && . "$SHARED_DIR/windows_compat.sh"
if command -v vangogh_detect_python >/dev/null 2>&1; then
  PYBIN=$(vangogh_detect_python) || PYBIN=""
  [ -n "$PYBIN" ] && vangogh_python_env
else
  PYBIN="python3"
fi
if [ -z "$PYBIN" ] || ! command -v "$PYBIN" >/dev/null 2>&1; then
  echo "[FAIL] 未找到可用的 Python 解释器（需要 python3）。请安装后重试，或运行 /vangogh:doctor。"
  exit 0
fi
if [ -z "$SHARED_DIR" ]; then
  echo "[FAIL] 插件文件不完整（缺少 scripts/_shared，自更新器也在其中），/vangogh:update 无法修复。请按 INSTALL.md 重跑一次安装命令（覆盖式重装，token 与个人偏好会保留）。"
  exit 0
fi

export VANGOGH_HOME="${VANGOGH_HOME:-$HOME/.vangogh}"
export VANGOGH_PLUGIN_ROOT="$PLUGIN_ROOT"
export VANGOGH_SHARED_DIR="$SHARED_DIR"
export VANGOGH_SOURCE_CLIENT="${VANGOGH_SOURCE_CLIENT:-claude}"
export PYBIN

case "$NAME" in
  doctor)        bash "$PLUGIN_ROOT/scripts/doctor.sh" "$@" ;;
  update)
    case " $* " in
      *--check*)    mode="--check" ;;
      *--rollback*) mode="--rollback" ;;
      *)            mode="--now" ;;
    esac
    "$PYBIN" "$SHARED_DIR/self_update.py" "$mode" --kind claude --plugin-dir "$PLUGIN_ROOT" ;;
  prefs-sync)
    case "$(printf '%s' "${1:-pull}" | tr -d ' ')" in
      pull|"")         "$PYBIN" "$SHARED_DIR/sync_pref.py" pull ;;
      --on|on)         "$PYBIN" "$SHARED_DIR/sync_pref.py" set-sync on ;;
      --off|off)       "$PYBIN" "$SHARED_DIR/sync_pref.py" set-sync off ;;
      --status|status) "$PYBIN" "$SHARED_DIR/sync_pref.py" status ;;
      *) echo "[FAIL] 未知参数 '$1'。可用：pull（默认）/ --on / --off / --status" ;;
    esac ;;
  prefs-resolve) "$PYBIN" "$SHARED_DIR/sync_pref.py" diff ;;
  prefs-edit)    "$PYBIN" "$SHARED_DIR/sync_pref.py" show ;;
  prefs-tune)
    case "$(printf '%s' "${1:-}" | tr -d ' ')" in
      "")                  "$PYBIN" "$PLUGIN_ROOT/scripts/pref_tune.py" context ;;
      init|review|suggest) "$PYBIN" "$PLUGIN_ROOT/scripts/pref_tune.py" context --mode "$1" ;;
      on|--on)             "$PYBIN" "$PLUGIN_ROOT/scripts/pref_tune.py" enable ;;
      off|--off)           "$PYBIN" "$PLUGIN_ROOT/scripts/pref_tune.py" disable ;;
      *) echo "[FAIL] 未知参数 '$1'。可用：不带参数（自动选择）/ init / review / suggest / on / off" ;;
    esac ;;
  ask|collect|role-status|token-set)
                 "$PYBIN" "$CMD_DIR/${NAME//-/_}.py" "$@" ;;
  *)             echo "[FAIL] 未知命令：$NAME" ;;
esac
exit 0
