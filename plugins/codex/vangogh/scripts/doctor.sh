#!/usr/bin/env bash
# vangogh Codex 客户端自检脚本。
#
# 之前 doctor 内嵌在 commands/doctor.md 的 bash code block 里，由 Codex 转交给用户 shell
# 执行；zsh NOMATCH + 深层嵌套 $()/heredoc 触发 cat/tail/sed/awk/tr 偶发 command not found。
# 把脚本搬到外部 .sh，doctor.md 只剩 trampoline，强制 bash 解释。

set +e

export PATH="/usr/bin:/bin:/usr/sbin:/sbin:$PATH"

# Locale 兜底：bash 3.2.57（macOS 默认）+ 任意 UTF-8 locale 触发参数展开 bug——
# 形如 "（$VAR）" 的字符串里，$VAR 会被吞掉并连带啃掉紧随多字节字符（如 `）`）的首字节，
# 输出表现为 "（X）"→"（��"。强制 C.UTF-8 让 macOS bash 退化为 POSIX 解析器
# （stdout 仍按字节透传，中文显示不受影响）；Linux 下 C.UTF-8 即 C-locale 的 UTF-8 变体。
# 必须在 bash 解析脚本之前生效——脚本内 `export LC_ALL=` 已经太晚，
# 因此用 exec 自重启把 LC_ALL 注入 bash 进程环境。
if [ "${LC_ALL:-}" != "C.UTF-8" ]; then
  export LC_ALL=C.UTF-8 LANG=C.UTF-8
  exec bash "$0" "$@"
fi

FIX_MODE=0
ARGS="${1:-}"
echo "$ARGS" | grep -qw -- '--fix' && FIX_MODE=1

if [ "$FIX_MODE" -eq 1 ]; then
  echo "=== vangogh Codex doctor --fix ==="
else
  echo "=== vangogh Codex doctor ==="
fi
echo

FIXES_APPLIED=0
FIXES_FAILED=0

_fix_ok()  { echo "[FIX]  $*"; FIXES_APPLIED=$((FIXES_APPLIED+1)); }
_fix_err() { echo "[FIX!] $*"; FIXES_FAILED=$((FIXES_FAILED+1)); }

VANGOGH_HOME="${VANGOGH_HOME:-$HOME/.vangogh}"
SCRIPT_SRC="${BASH_SOURCE[0]:-$0}"
if [ -n "${VANGOGH_PLUGIN_DIR:-}" ]; then
  PLUGIN_DIR_GUESS="$VANGOGH_PLUGIN_DIR"
elif [ -n "${CODEX_PLUGIN_ROOT:-}" ]; then
  PLUGIN_DIR_GUESS="$CODEX_PLUGIN_ROOT"
else
  PLUGIN_DIR_GUESS="$(cd "$(dirname "$SCRIPT_SRC")/.." 2>/dev/null && pwd)"
  if [ ! -d "$PLUGIN_DIR_GUESS/scripts" ]; then
    PLUGIN_DIR_GUESS="$HOME/.vangogh/codex-plugin"
  fi
fi


# Windows 编码兼容层
for _wc in "$PLUGIN_DIR_GUESS/scripts/_shared/windows_compat.sh" \
           "$PLUGIN_DIR_GUESS/../../_shared/windows_compat.sh"; do
  [ -r "$_wc" ] && . "$_wc" && break
done
if command -v vangogh_detect_python >/dev/null 2>&1; then
  PYBIN=$(vangogh_detect_python) || { echo "[FAIL] 未找到可用 Python 解释器" >&2; exit 1; }
  vangogh_python_env
else
  PYBIN="python3"
fi

PROJECT_DIR="$(pwd)"
TOKEN=$(cat "$VANGOGH_HOME/token" 2>/dev/null)

echo "--- 基础配置 ---"
if [ -z "$TOKEN" ]; then
  echo "[FAIL] token 未配置（请把 token 写入 ~/.vangogh/token 并 chmod 600）"
else
  TOKEN_MODE=$(stat -f '%Lp' "$VANGOGH_HOME/token" 2>/dev/null || stat -c '%a' "$VANGOGH_HOME/token" 2>/dev/null)
  if [ "$TOKEN_MODE" = "600" ]; then
    echo "[OK]   token 已配置（长度=${#TOKEN}，权限=600）"
  else
    echo "[WARN] token 已配置但权限=${TOKEN_MODE:-?}，建议 chmod 600 ~/.vangogh/token"
    if [ "$FIX_MODE" -eq 1 ]; then
      chmod 600 "$VANGOGH_HOME/token" \
        && _fix_ok "chmod 600 $VANGOGH_HOME/token" \
        || _fix_err "chmod 600 失败"
    fi
  fi
fi

if [ -n "${VANGOGH_TOKEN:-}" ]; then
  echo "[OK]   VANGOGH_TOKEN 已注入 Codex 进程环境"
else
  echo "[WARN] VANGOGH_TOKEN 未设置；MCP server 可能无法带认证头请求网关（需在 Codex 环境变量配置，无法自动修复）"
fi

if [ -z "${VANGOGH_GATEWAY_URL:-}" ]; then
  echo "[FAIL] VANGOGH_GATEWAY_URL 未设置（需在环境变量配置，无法自动修复）"
else
  echo "[OK]   gateway=$VANGOGH_GATEWAY_URL"
  curl -fsS --max-time 5 "$VANGOGH_GATEWAY_URL/healthz" >/dev/null \
    && echo "[OK]   gateway /healthz 可达" \
    || echo "[FAIL] gateway /healthz 不可达（请检查服务是否运行）"
fi

echo
echo "--- 本地文件 ---"
if [ -r "$VANGOGH_HOME/preferences.md" ]; then
  echo "[OK]   preferences.md 存在"
else
  echo "[WARN] preferences.md 不存在"
  if [ "$FIX_MODE" -eq 1 ]; then
    DEFAULT_PREF=""
    for base in "$PLUGIN_DIR_GUESS/defaults" "$HOME/.vangogh/codex-plugin/defaults"; do
      [ -r "$base/preferences.md" ] && DEFAULT_PREF="$base/preferences.md" && break
    done
    mkdir -p "$VANGOGH_HOME"
    if [ -n "$DEFAULT_PREF" ]; then
      cp "$DEFAULT_PREF" "$VANGOGH_HOME/preferences.md" \
        && _fix_ok "从 $DEFAULT_PREF 复制 preferences.md" \
        || _fix_err "复制 preferences.md 失败"
    else
      printf '# vangogh 个人偏好\n\n' > "$VANGOGH_HOME/preferences.md" \
        && _fix_ok "创建空 preferences.md（建议补充偏好内容）" \
        || _fix_err "创建 preferences.md 失败"
    fi
  else
    echo "       提示：SessionStart 或 bootstrap 会尝试创建"
  fi
fi

if [ -d "$VANGOGH_HOME/cache" ]; then
  echo "[OK]   cache 目录存在"
else
  echo "[WARN] cache 目录缺失"
  if [ "$FIX_MODE" -eq 1 ]; then
    mkdir -p "$VANGOGH_HOME/cache" \
      && _fix_ok "mkdir -p $VANGOGH_HOME/cache" \
      || _fix_err "创建 cache 目录失败"
  fi
fi

# 偏好同步链路
PREF_META="$VANGOGH_HOME/preferences.meta.json"
if [ -r "$PREF_META" ]; then
  "$PYBIN" - "$PREF_META" <<'PY' 2>/dev/null || echo "[WARN] preferences.meta.json 解析失败"
import json, sys
m = json.load(open(sys.argv[1]))
enabled = m.get("sync_enabled", True)
print(f"[{'OK' if enabled else 'INFO'}]   sync_enabled={enabled}")
print(f"[OK]   local.version={m.get('version', 0)}  dirty={m.get('dirty', False)}")
print(f"[OK]   last_pull_at={m.get('last_pull_at') or '(从未)'}  last_push_at={m.get('last_push_at') or '(从未)'}")
conflict = m.get("last_conflict_at")
if conflict:
    remote = m.get("last_conflict_remote_path") or "(未知)"
    print(f"[WARN] 未处理的偏好冲突：last_conflict_at={conflict}")
    print(f"       提示：跑 /vangogh:prefs-resolve 处理 remote={remote}")
PY
  RC=$(find "$VANGOGH_HOME" -maxdepth 1 -type f -name 'preferences.remote-*.md' 2>/dev/null | wc -l | tr -d ' ')
  if [ "${RC:-0}" -gt 0 ]; then
    echo "[WARN] 检测到 $RC 份 preferences.remote-*.md 未处理"
    echo "       提示：跑 /vangogh:prefs-resolve"
  fi
else
  echo "[INFO] preferences.meta.json 尚未生成（首次同步后产生）"
fi

for s in bootstrap.sh list_cached_roles.py mask_diff.py append_pref.py detect_data_tool_use.py collection_hint.py gateway_tool.py; do
  if [ -e "$PLUGIN_DIR_GUESS/scripts/$s" ]; then
    if [ -x "$PLUGIN_DIR_GUESS/scripts/$s" ] || [ "${s##*.}" = "py" ]; then
      echo "[OK]   脚本可用：$PLUGIN_DIR_GUESS/scripts/$s"
    else
      echo "[WARN] 脚本不可执行：$PLUGIN_DIR_GUESS/scripts/$s"
      if [ "$FIX_MODE" -eq 1 ]; then
        chmod +x "$PLUGIN_DIR_GUESS/scripts/$s" \
          && _fix_ok "chmod +x $PLUGIN_DIR_GUESS/scripts/$s" \
          || _fix_err "chmod +x $PLUGIN_DIR_GUESS/scripts/$s 失败"
      fi
    fi
  else
    echo "[FAIL] 缺少脚本：$PLUGIN_DIR_GUESS/scripts/$s"
  fi
done

if [ -r "$PLUGIN_DIR_GUESS/scripts/gateway_tool.py" ]; then
  if "$PYBIN" "$PLUGIN_DIR_GUESS/scripts/gateway_tool.py" --help >/dev/null 2>&1; then
    echo "[OK]   gateway_tool.py 可由默认 "$PYBIN" 加载"
  else
    echo "[FAIL] gateway_tool.py 无法由默认 "$PYBIN" 加载；请检查 Python 兼容性"
  fi

  if grep -q 'SUBMIT_TOOL = "submit_feedback"' "$PLUGIN_DIR_GUESS/scripts/gateway_tool.py" \
    && grep -q -- '--staging-path' "$PLUGIN_DIR_GUESS/scripts/gateway_tool.py"; then
    echo "[OK]   gateway_tool.py 支持 submit_feedback staging 上报"
  else
    echo "[WARN] gateway_tool.py 不支持 submit_feedback staging 上报；当前插件过旧，collect 确认后无法入池"
  fi
fi

CACHED_PLUGIN_ROOT="$HOME/.codex/plugins/cache/local/vangogh"
if [ -d "$CACHED_PLUGIN_ROOT" ]; then
  # 用 find 替代 glob 循环，避免 zsh NOMATCH（虽然本脚本走 bash 解释，保留防御性写法）
  while IFS= read -r cached_helper; do
    [ -e "$cached_helper" ] || continue
    cached_ver=$(basename "$(dirname "$(dirname "$cached_helper")")")
    if grep -q 'SUBMIT_TOOL = "submit_feedback"' "$cached_helper" \
      && grep -q -- '--staging-path' "$cached_helper"; then
      echo "[OK]   Codex 缓存插件 $cached_ver 支持 submit_feedback"
    else
      echo "[WARN] Codex 缓存插件 $cached_ver 过旧：$cached_helper 不支持 submit_feedback；请安装新版本并重启 Codex"
    fi
  done < <(find "$CACHED_PLUGIN_ROOT" -maxdepth 3 -type f -name 'gateway_tool.py' -path '*/scripts/*' 2>/dev/null)
fi

STATE_FILE="$PROJECT_DIR/.codex/vangogh/loaded-roles.json"
if [ -r "$STATE_FILE" ]; then
  echo "[OK]   Codex 会话角色状态存在：$STATE_FILE"
else
  echo "[WARN] Codex 会话角色状态不存在：$STATE_FILE（重启 Codex 后 SessionStart hook 会生成）"
fi

echo
echo "--- Codex 插件 manifest / bundled hooks ---"
PLUGIN_JSON_PATH="$PLUGIN_DIR_GUESS/.codex-plugin/plugin.json"
HOOKS_JSON_PATH="$PLUGIN_DIR_GUESS/hooks.json"
if [ -r "$PLUGIN_JSON_PATH" ]; then
  "$PYBIN" - "$PLUGIN_JSON_PATH" <<'PY' 2>/dev/null || echo "[WARN] plugin.json 无法解析"
import json
import sys
path = sys.argv[1]
data = json.load(open(path, encoding="utf-8"))
prompts = ((data.get("interface") or {}).get("defaultPrompt") or [])
count = len(prompts) if isinstance(prompts, list) else 0
if count <= 3:
    print(f"[OK]   defaultPrompt 数量={count}（符合 Codex <=3 限制）")
else:
    print(f"[WARN] defaultPrompt 数量={count}，Codex 会忽略超限配置；请升级插件包")
if "hooks" in data:
    print("[FAIL] plugin.json 含 Codex 当前 manifest 校验不接受的 hooks 字段；请升级插件包")
else:
    print("[OK]   plugin.json 未包含非法 hooks 字段（bundled hooks 由 hooks.json 自动发现）")
if data.get("mcpServers") == "./.mcp.json":
    print("[OK]   plugin.json 声明 mcpServers=./.mcp.json")
else:
    print(f"[WARN] plugin.json mcpServers={data.get('mcpServers')!r}，请确认 .mcp.json 是否会被打包")
PY
else
  echo "[FAIL] 缺少 plugin.json：$PLUGIN_JSON_PATH"
fi

if [ -r "$HOOKS_JSON_PATH" ]; then
  "$PYBIN" - "$HOOKS_JSON_PATH" <<'PY' 2>/dev/null || echo "[WARN] hooks.json 无法解析"
import json
import sys
path = sys.argv[1]
hooks = json.load(open(path, encoding="utf-8")).get("hooks", {})
required = {"SessionStart", "PreToolUse"}
missing = sorted(required - set(hooks))
if missing:
    print("[FAIL] hooks.json 缺少事件：" + ",".join(missing))
else:
    print("[OK]   hooks.json 可读且包含 SessionStart / PreToolUse")
PY
  for h in session-start.sh pre-tool-use.sh; do
    if [ -r "$PLUGIN_DIR_GUESS/hooks/$h" ]; then
      echo "[OK]   hook 可读：$PLUGIN_DIR_GUESS/hooks/$h"
    else
      echo "[FAIL] hook 缺失或不可读：$PLUGIN_DIR_GUESS/hooks/$h"
    fi
  done
else
  echo "[FAIL] hooks.json 缺失或不可读：$HOOKS_JSON_PATH"
fi

echo
echo "--- 网关侧可用角色 ---"
if [ -z "$TOKEN" ]; then
  echo "[WARN] 跳过（token 未配置）"
elif [ -z "${VANGOGH_GATEWAY_URL:-}" ]; then
  echo "[WARN] 跳过（VANGOGH_GATEWAY_URL 未设置）"
else
  RESP=$(curl -fsS --max-time 5 -A "vangogh-doctor/0.1.0" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -X POST "$VANGOGH_GATEWAY_URL/mcp/v1/list_role_packs" -d '{}' 2>/dev/null)
  if [ -z "$RESP" ]; then
    echo "[FAIL] list_role_packs 调用失败"
  else
    echo "$RESP" | "$PYBIN" -m json.tool 2>/dev/null || printf '%s\n' "$RESP"
  fi
fi

echo
echo "--- 本地已缓存角色 ---"
CACHED_LIST=$("$PYBIN" "$PLUGIN_DIR_GUESS/scripts/list_cached_roles.py" "$VANGOGH_HOME/cache" 2>/dev/null)
if [ -n "$CACHED_LIST" ]; then
  printf '%s\n' "$CACHED_LIST" | while IFS=$'\t' read -r role ver; do
    echo "[OK]   $role (v$ver)"
  done
elif [ -n "$TOKEN" ]; then
  echo "[WARN] 本地缓存为空"
  if [ "$FIX_MODE" -eq 1 ]; then
    BOOTSTRAP="$PLUGIN_DIR_GUESS/scripts/bootstrap.sh"
    if [ -x "$BOOTSTRAP" ] && [ -n "${VANGOGH_GATEWAY_URL:-}" ]; then
      echo "       正在运行 bootstrap.sh 拉取角色包..."
      bash "$BOOTSTRAP" \
        && _fix_ok "bootstrap.sh 执行成功，角色包已拉取" \
        || _fix_err "bootstrap.sh 执行失败，请查看输出"
    else
      _fix_err "未找到 bootstrap.sh 或缺少 VANGOGH_GATEWAY_URL"
    fi
  else
    echo "       提示：运行 bash $PLUGIN_DIR_GUESS/scripts/bootstrap.sh 进行首次拉取"
  fi
else
  echo "[INFO] 跳过（token 未配置）"
fi

# 数据源连通性：每个本地缓存角色调用一次 check_role_reachability。
echo
echo "--- 数据源连通性 ---"
if [ -z "$TOKEN" ] || [ -z "${VANGOGH_GATEWAY_URL:-}" ]; then
  echo "[INFO] 跳过（token 或 gateway 未配置）"
elif [ -z "$CACHED_LIST" ]; then
  echo "[INFO] 跳过（本地无缓存角色）"
else
  while IFS=$'\t' read -r role _ver; do
    [ -z "$role" ] && continue
    echo "[INFO] 探测角色：$role"
    RES=$(curl -s --max-time 60 -A "vangogh-doctor/0.1.0" \
      -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
      -X POST "$VANGOGH_GATEWAY_URL/mcp/v1/check_role_reachability" \
      -d "$(printf '{"role_code":"%s"}' "$role")" \
      -D - -w '\n%{http_code}' 2>/dev/null)
    CODE=$(printf '%s' "$RES" | tail -n1)
    REST=$(printf '%s' "$RES" | sed '$d')
    HEADERS=$(printf '%s' "$REST" | awk '/^\r?$/{exit} {print}')
    BODY=$(printf '%s' "$REST" | awk 'flag{print} /^\r?$/{flag=1}')
    TRACE=$(printf '%s' "$HEADERS" | awk 'tolower($1)=="x-vangogh-trace-id:"{print $2}' | tr -d '\r')

    if [ "$CODE" = "200" ]; then
      BODY_ENV="$BODY" "$PYBIN" - "$role" <<'PY'
import json, os, sys
role = sys.argv[1]
try:
    data = json.loads(os.environ.get("BODY_ENV", ""))
except Exception:
    print(f"[WARN] check_role_reachability({role}) 响应解析失败")
    sys.exit(0)
ok = data.get("tables_ok") or []
bad = data.get("tables_unreachable") or []
for t in ok:
    print(f"[OK]   {t}")
for entry in bad:
    print(f"[FAIL] {entry.get('table','?')}  code={entry.get('code','?')}")
    if entry.get("hint"):
        print(f"       提示：{entry['hint']}")
    if entry.get("fix_command"):
        print(f"       建议：{entry['fix_command']}")
    excerpt = entry.get("engine_message_excerpt")
    if excerpt:
        print(f"       引擎报错：{excerpt}")
PY
      if [ -n "$TRACE" ] && printf '%s' "$BODY" | grep -qE 'BACKEND_(TABLE|COLUMN)_MISSING'; then
        echo "       建议：/vangogh:collect 上报 infra_bug，trace_id=$TRACE"
      fi
    else
      ERR_CODE=$(printf '%s' "$BODY" | "$PYBIN" -c "
import json, sys
try: print(json.load(sys.stdin).get('error', {}).get('code', ''))
except Exception: pass
" 2>/dev/null)
      LINE="[FAIL] check_role_reachability($role)  HTTP $CODE  code=${ERR_CODE:-?}"
      [ -n "$TRACE" ] && LINE="$LINE  trace=$TRACE"
      echo "$LINE"
      case "$ERR_CODE" in
        ROLE_NOT_GRANTED)
          echo "       提示：本 token 未授权 $role → ACL 与缓存漂移，重新 bootstrap"
          ;;
        RATE_LIMITED)
          echo "       提示：被网关限流，doctor 的 User-Agent 旁路未生效，请确认服务端版本"
          ;;
        TOOL_NOT_FOUND)
          echo "       提示：网关版本过旧（缺 check_role_reachability），请升级 gateway >= 0.2"
          ;;
        INTERNAL_ERROR|"")
          [ -n "$TRACE" ] && echo "       建议：把 trace_id=$TRACE 反馈到服务端日志排查"
          ;;
      esac
    fi
  done <<EOF
$CACHED_LIST
EOF
fi

echo
echo "--- data-collector 链路 ---"
DC_CACHE_MD="$VANGOGH_HOME/cache/system-agent-data-collector.md"
DC_CACHE_SUM="$VANGOGH_HOME/cache/system-agent-data-collector.checksum"
if [ -r "$DC_CACHE_MD" ]; then
  echo "[OK]   data-collector 已缓存：$DC_CACHE_MD"
  if grep -q '非 preference candidate 必须包含 `target_kind`、`target_code`' "$DC_CACHE_MD"; then
    echo "[WARN] data-collector 缓存仍是强结构旧契约；请运行 bootstrap 或重启 Codex 刷新"
  elif grep -q '最小字段' "$DC_CACHE_MD" || grep -q '轻量反馈' "$DC_CACHE_MD"; then
    echo "[OK]   data-collector 使用轻量反馈契约"
  else
    echo "[INFO] data-collector 契约版本无法从文本判断；如 collect 上报失败，请先刷新缓存"
  fi
else
  echo "[WARN] data-collector 缓存不存在：$DC_CACHE_MD"
  if [ "$FIX_MODE" -eq 1 ] && [ -n "$TOKEN" ] && [ -n "${VANGOGH_GATEWAY_URL:-}" ]; then
    BOOTSTRAP="$PLUGIN_DIR_GUESS/scripts/bootstrap.sh"
    if [ -x "$BOOTSTRAP" ]; then
      echo "       正在运行 bootstrap.sh 拉取 data-collector..."
      bash "$BOOTSTRAP" >/dev/null 2>&1 \
        && _fix_ok "bootstrap.sh 已拉取 data-collector 缓存" \
        || _fix_err "bootstrap.sh 执行失败"
    else
      _fix_err "未找到 bootstrap.sh"
    fi
  fi
fi

if [ -n "$TOKEN" ] && [ -n "${VANGOGH_GATEWAY_URL:-}" ] && [ -r "$DC_CACHE_SUM" ]; then
  LOCAL_SUM=$(cat "$DC_CACHE_SUM")
  REMOTE=$(curl -fsS --max-time 5 -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -X POST "$VANGOGH_GATEWAY_URL/mcp/v1/get_system_agent" \
    -d "$(printf '{"name":"data-collector","local_checksum":"%s"}' "$LOCAL_SUM")" 2>/dev/null)
  if echo "$REMOTE" | grep -q '"status":"not_modified"'; then
    echo "[OK]   data-collector checksum 与服务端一致"
  elif [ -n "$REMOTE" ]; then
    echo "[WARN] data-collector 服务端有新版本，下次 SessionStart 将刷新"
  else
    echo "[WARN] 无法校验 data-collector checksum（网关不可达或接口失败）"
  fi
else
  echo "[INFO] 跳过 checksum 校验（缺 token、gateway 或本地 checksum）"
fi

echo "[INFO] data-collector 触发方式：模型自驱（in-band，每会话至多一次）或手动 /vangogh:collect；已无 Stop hook 与时间节流。"
echo "[INFO] data-collector 打分模式：${VANGOGH_DATA_COLLECTOR_MODE:-balanced}（collection_hint 在 /vangogh ask 命令路径内使用）"
MARKER_FILE="$PROJECT_DIR/.codex/vangogh/used-data-tool.jsonl"
if [ -r "$MARKER_FILE" ]; then
  echo "[OK]   fallback marker 存在：$MARKER_FILE"
  "$PYBIN" - "$MARKER_FILE" <<'PY' 2>/dev/null || true
import json
import sys
path = sys.argv[1]
last = None
with open(path, encoding="utf-8", errors="ignore") as fp:
    for line in fp:
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if obj.get("source") == "codex-shell-fallback":
            last = obj
if last:
    print("[INFO] 最近 fallback 数据工具: {tool} role={role_code} ts={ts} trace={trace_id}".format(**last))
else:
    print("[WARN] fallback marker 中没有有效记录")
PY
else
  echo "[INFO] fallback marker 暂无：$MARKER_FILE"
fi
echo "[INFO] 若 Codex 本会话未暴露 vangogh MCP namespace，但 gateway 可达，请用 $PLUGIN_DIR_GUESS/scripts/gateway_tool.py 作为受控 fallback；成功后 collection_hint 与 /vangogh collect 会识别 marker。"

echo
echo "--- collection_hint 打分模拟（/vangogh ask 命令路径） ---"
TRANSCRIPT_PATH="${CODEX_TRANSCRIPT_PATH:-${TRANSCRIPT_PATH:-}}"
if [ -z "$TRANSCRIPT_PATH" ]; then
  TRANSCRIPT_PATH=$("$PYBIN" - "$PROJECT_DIR" <<'PY' 2>/dev/null || true
import json
import sys
from pathlib import Path
project = sys.argv[1]
root = Path.home() / ".codex" / "sessions"
best = None
for path in root.glob("*/*/*/*.jsonl"):
    try:
        with path.open(encoding="utf-8", errors="ignore") as fp:
            first = fp.readline()
        obj = json.loads(first)
    except Exception:
        continue
    payload = obj.get("payload") or {}
    if obj.get("type") == "session_meta" and payload.get("cwd") == project:
        if best is None or path.stat().st_mtime > best.stat().st_mtime:
            best = path
if best:
    print(best)
PY
)
fi

if [ -z "$TRANSCRIPT_PATH" ] || [ ! -r "$TRANSCRIPT_PATH" ]; then
  echo "[INFO] 未发现当前项目可读 transcript，跳过模拟"
else
  echo "[OK]   transcript: $TRANSCRIPT_PATH"
  HINT_SCRIPT="$PLUGIN_DIR_GUESS/scripts/collection_hint.py"
  if [ -r "$HINT_SCRIPT" ]; then
    HINT=$("$PYBIN" "$HINT_SCRIPT" "$TRANSCRIPT_PATH" "$PROJECT_DIR" --mode "${VANGOGH_DATA_COLLECTOR_MODE:-balanced}" 2>/dev/null)
    printf '%s\n' "$HINT" | sed 's/^/[INFO] /'
    SHOULD=$(printf '%s\n' "$HINT" | sed -n 's/^SHOULD_PROMPT=//p')
    if [ "$SHOULD" = "1" ]; then
      echo "[INFO] 本轮判断为应提示整理：由模型自驱（in-band，每会话至多一次）或 /vangogh ask 结束前兜底提示发起；也可手动 /vangogh collect。"
    fi
  else
    echo "[WARN] 缺少 collection_hint.py，无法模拟 collection_hint 打分"
  fi
fi

echo
echo "--- 插件包版本 ---"
LOCAL_PLUGIN_VER=$("$PYBIN" -c "
import json, sys
try:
    print(json.load(open(sys.argv[1]))['version'])
except:
    print('')
" "$PLUGIN_JSON_PATH" 2>/dev/null || true)

if [ -z "$LOCAL_PLUGIN_VER" ]; then
  echo "[WARN] 无法读取本地插件版本（$PLUGIN_JSON_PATH 缺失）"
elif [ -n "${VANGOGH_GATEWAY_URL:-}" ]; then
  REMOTE_PLUGIN_INFO=$(curl -fsS --max-time 5 "$VANGOGH_GATEWAY_URL/download/codex-plugin/plugin-version.json" 2>/dev/null || true)
  if [ -z "$REMOTE_PLUGIN_INFO" ]; then
    echo "[INFO] 插件版本（本地 $LOCAL_PLUGIN_VER）——无法获取服务端版本（网关不可达或无版本文件）"
  else
    REMOTE_PLUGIN_VER=$("$PYBIN" -c "
import json, sys
try:
    print(json.loads(sys.argv[1]).get('version',''))
except:
    print('')
" "$REMOTE_PLUGIN_INFO" 2>/dev/null || true)
    if [ -z "$REMOTE_PLUGIN_VER" ]; then
      echo "[WARN] 服务端版本文件格式异常：$REMOTE_PLUGIN_INFO"
    elif [ "$REMOTE_PLUGIN_VER" = "$LOCAL_PLUGIN_VER" ]; then
      echo "[OK]   插件已是最新（版本 $LOCAL_PLUGIN_VER）"
    else
      echo "[WARN] 插件有新版本（当前 $LOCAL_PLUGIN_VER → 最新 $REMOTE_PLUGIN_VER），建议重新安装"
      if [ "$FIX_MODE" -eq 1 ]; then
        echo "       重新安装命令（请手动执行，不自动覆盖）："
        echo "       curl -fsSL $VANGOGH_GATEWAY_URL/download/codex-plugin/vangogh-codex-plugin-latest.tar.gz | tar -xz -C ~/.vangogh/codex-plugin/"
      fi
    fi
  fi
else
  echo "[INFO] 插件版本（本地 $LOCAL_PLUGIN_VER）——跳过服务端检查（VANGOGH_GATEWAY_URL 未设置）"
fi

# fix 摘要
if [ "$FIX_MODE" -eq 1 ]; then
  echo
  echo "--- fix 摘要 ---"
  echo "已修复：${FIXES_APPLIED} 项，失败：${FIXES_FAILED} 项"
  if [ "$FIXES_APPLIED" -gt 0 ]; then
    echo "[提示] 建议重新运行 /vangogh:doctor 确认修复结果"
  fi
  if [ "$FIXES_FAILED" -gt 0 ]; then
    echo "[提示] 有 ${FIXES_FAILED} 项无法自动修复，请根据上方提示手动处理"
  fi
fi
