#!/usr/bin/env bash
# windows_compat.sh —— vangogh Windows 兼容层（shell 侧）
#
# 用法：在 bootstrap.sh / doctor.sh / commands heredoc 入口处 source 本文件，
#       然后：PYBIN=$(vangogh_detect_python) || exit 1; vangogh_python_env
#
# 设计：
#   - mac/linux 一律退化为原行为（python3 + 不动环境变量）
#   - Windows（msys/cygwin/带 WINDIR）走探测分支：
#       优先级 $VANGOGH_PYTHON > $CODEX_BUNDLED_PYTHON > py -3 > python.exe > python3
#       命中 Microsoft Store WindowsApps 占位 stub 时拒绝，stderr 打印引导
#   - vangogh_python_env 仅在 Windows 下导出 PYTHONUTF8=1 PYTHONIOENCODING=utf-8
#
# 多次 source 安全：函数定义幂等，无副作用。

vangogh_is_windows() {
  case "${OSTYPE:-}" in
    msys*|cygwin*|win32*) return 0 ;;
  esac
  [[ -n "${WINDIR:-}" ]] && return 0
  return 1
}

# 校验候选 Python 是否可用且不是 Microsoft Store WindowsApps stub。
# stdin: 候选可执行（绝对路径或命令名）
# return: 0 OK / 1 不可用
vangogh__validate_python() {
  local cand="$1"
  [[ -z "$cand" ]] && return 1
  # WindowsApps stub 的 path 通常含 \WindowsApps\，且执行无输出
  case "$cand" in
    *WindowsApps*|*windowsapps*) return 1 ;;
  esac
  # 用 --version 试探；stub 会触发 Store 打开但 stdout 为空、exit !=0
  local ver
  ver=$("$cand" --version 2>&1) || return 1
  [[ "$ver" == Python* ]] || return 1
  return 0
}

# 输出可用 Python 解释器命令名或绝对路径到 stdout；失败时 stderr 打印引导并返回 1。
vangogh_detect_python() {
  if ! vangogh_is_windows; then
    echo python3
    return 0
  fi

  local cand
  # 1) 用户显式指定
  if [[ -n "${VANGOGH_PYTHON:-}" ]] && vangogh__validate_python "$VANGOGH_PYTHON"; then
    echo "$VANGOGH_PYTHON"; return 0
  fi
  # 2) Codex 自带 Python（若环境变量存在）
  if [[ -n "${CODEX_BUNDLED_PYTHON:-}" ]] && vangogh__validate_python "$CODEX_BUNDLED_PYTHON"; then
    echo "$CODEX_BUNDLED_PYTHON"; return 0
  fi
  # 3) py launcher：解析为绝对路径返回单 token，避免下游 "$PYBIN" 引号膨胀
  if command -v py >/dev/null 2>&1; then
    local py_exec
    py_exec=$(py -3 -c "import sys; print(sys.executable)" 2>/dev/null | tr -d '\r')
    if [[ -n "$py_exec" ]] && vangogh__validate_python "$py_exec"; then
      echo "$py_exec"; return 0
    fi
  fi
  # 4) where python.exe 全表扫描，排除 WindowsApps stub
  if command -v where >/dev/null 2>&1; then
    while IFS= read -r cand; do
      [[ -z "$cand" ]] && continue
      vangogh__validate_python "$cand" && { echo "$cand"; return 0; }
    done < <(where python.exe 2>/dev/null | tr -d '\r')
  fi
  # 5) python.exe in PATH
  if command -v python.exe >/dev/null 2>&1; then
    cand=$(command -v python.exe)
    vangogh__validate_python "$cand" && { echo "$cand"; return 0; }
  fi
  # 6) python3 兜底
  if command -v python3 >/dev/null 2>&1; then
    cand=$(command -v python3)
    vangogh__validate_python "$cand" && { echo "$cand"; return 0; }
  fi

  printf '%s\n' \
    "[vangogh] 未找到可用 Python 解释器。" \
    "[vangogh] 提示：1) 安装 Python 3.10+（https://www.python.org/downloads/）；" \
    "[vangogh]       2) 或设置环境变量 VANGOGH_PYTHON 指向解释器绝对路径；" \
    "[vangogh]       3) 若 'python3' 命中 Microsoft Store 占位程序，请到「设置 → 应用 → 应用执行别名」关闭 python3/python 别名。" \
    >&2
  return 1
}

# 仅 Windows：导出 UTF-8 环境变量，强制 Python I/O 走 UTF-8，避开 GBK。
vangogh_python_env() {
  if vangogh_is_windows; then
    export PYTHONUTF8=1
    export PYTHONIOENCODING=utf-8
  fi
}
