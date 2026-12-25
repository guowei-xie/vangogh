#!/usr/bin/env bash
# vangogh Claude Code 客户端自检脚本。
#
# 之前 doctor 内嵌在 commands/doctor.md 的 bash code block 里，由 Claude Code
# 直接交给用户 shell（macOS 上是 zsh）执行。带来两类问题：
#   1) zsh 默认 NOMATCH：`ls ~/.vangogh/env.bak-*` 在 glob 不匹配时
#      `2>/dev/null` 屏蔽的是 ls 的 stderr，但 zsh 在 glob 解析阶段就报错。
#   2) Claude Code 通过 eval 包装 markdown 内嵌脚本，深层 `$()` + heredoc
#      嵌套时 cat/tail/sed/awk/tr 偶发 `command not found`。
#
# 把整段脚本搬到外部 .sh 文件，doctor.md 只剩 trampoline，强制走 bash 解释，
# 同时把 ls glob 全部改成 find，从源头规避 zsh 兼容性陷阱。

set +e

# PATH 兜底：极少数环境下 doctor 启动时 PATH 不含 /usr/bin、/bin（observed in
# Claude Code eval 包装层），导致 cat/tail/sed 这些 BSD 工具找不到。
export PATH="/usr/bin:/bin:/usr/sbin:/sbin:$PATH"

# 注意：macOS 自带 bash 3.2 在 UTF-8 locale 下会把 "$VAR（" 里全角字符的首字节吞进变量名。
# 变量后面紧跟中文或全角符号时一律写成 ${VAR}（tests/unit/test_client_structure.py 有检查）。

# 桌面端兜底：先记录「自取 env 之前」进程是否带 VANGOGH_GATEWAY_URL，用于区分桌面 vs CLI——
# 桌面 App 从 GUI 启动不继承 shell 环境，这个变量为空；CLI（source 过 env 的终端）则非空。
# 随后自取持久化 env，让 doctor 后续的网关/MCP 探针在桌面端也能拿到地址（对齐 bootstrap.sh）。
PRE_SOURCE_GATEWAY="${VANGOGH_GATEWAY_URL:-}"
PRE_SOURCE_HOME="${VANGOGH_HOME:-}"
PRE_SOURCE_TOKEN="${VANGOGH_TOKEN:-}"   # 旧版 env 文件会重新导出 VANGOGH_TOKEN，要在 source 之前记
VANGOGH_HOME="${VANGOGH_HOME:-$HOME/.vangogh}"
[ -r "$VANGOGH_HOME/env" ] && . "$VANGOGH_HOME/env"

FIX_MODE=0
ARGS="${1:-}"
echo "$ARGS" | grep -qw -- '--fix' && FIX_MODE=1

if [ "$FIX_MODE" -eq 1 ]; then
  echo "=== vangogh doctor --fix ==="
else
  echo "=== vangogh doctor ==="
fi
echo

# === 早期初始化：PLUGIN_DIR_GUESS + windows_compat + PYBIN ===
# 必须在第一次使用 $PYBIN（MCP 探针 / plugin.json / _naming.json / transcript 解析）之前。
# 否则 $PYBIN 为空字符串，bash 执行 `"" -c ...` 失败但被 2>/dev/null 吞掉，
# 导致 MCP_PV 空、EXPECTED 空、mcpServerConfig 检测反向通过等静默故障。
# 默认取本脚本所在插件目录：从哪个插件跑的 doctor，就检查哪个插件。
_DOCTOR_SELF_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." 2>/dev/null && pwd)"
PLUGIN_DIR_GUESS="${PLUGIN_DIR:-${CLAUDE_PLUGIN_ROOT:-${VANGOGH_PLUGIN_ROOT:-${_DOCTOR_SELF_ROOT:-$HOME/.vangogh/plugin}}}}"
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

FIXES_APPLIED=0
FIXES_FAILED=0

_fix_ok()  { echo "[FIX]  $*"; FIXES_APPLIED=$((FIXES_APPLIED+1)); }
_fix_err() { echo "[FIX!] $*"; FIXES_FAILED=$((FIXES_FAILED+1)); }

# 请求头带真实版本号（_shared/vangogh_version.py），服务端审计能看出是哪一版 doctor
DOCTOR_UA="vangogh-doctor/dev"
for _sd in "$PLUGIN_DIR_GUESS/scripts/_shared" "$PLUGIN_DIR_GUESS/../../_shared"; do
  if [ -f "$_sd/vangogh_version.py" ]; then
    DOCTOR_UA=$("$PYBIN" "$_sd/vangogh_version.py" user-agent doctor "$PLUGIN_DIR_GUESS" 2>/dev/null || echo "$DOCTOR_UA")
    break
  fi
done

# 1. token
TOKEN=$(cat ~/.vangogh/token 2>/dev/null)
if [ -z "$TOKEN" ]; then
  echo "[FAIL] token 未配置（运行 /vangogh:token-set <token>）"
else
  TOKEN_MODE=$(stat -f '%Lp' ~/.vangogh/token 2>/dev/null || stat -c '%a' ~/.vangogh/token 2>/dev/null)
  if [ "$TOKEN_MODE" = "600" ]; then
    echo "[OK]   token 已配置（长度=${#TOKEN}，权限=600）"
  else
    echo "[WARN] token 已配置但权限=${TOKEN_MODE:-?}，建议 chmod 600 ~/.vangogh/token"
    if [ "$FIX_MODE" -eq 1 ]; then
      chmod 600 ~/.vangogh/token \
        && _fix_ok "chmod 600 ~/.vangogh/token" \
        || _fix_err "chmod 600 失败"
    fi
  fi
fi

# 2. 网关地址与连接三步自检（_shared/vangogh_probe.py）：握手 → 工具清单核对 → list_role_packs。
# 只测握手证明不了什么：网关对任意协议版本都回显成功；三步都过才说明 token 有效、
# MCP 通道可用、模型拿得到取数工具。失败时按 token 无效 / 限流 / 网络不通分别提示。
SHARED_PROBE_DIR=""
for cand in "$PLUGIN_DIR_GUESS/scripts/_shared" "$PLUGIN_DIR_GUESS/../../_shared"; do
  [ -f "$cand/vangogh_probe.py" ] && SHARED_PROBE_DIR="$cand" && break
done
if [ -z "$VANGOGH_GATEWAY_URL" ] && [ -n "$SHARED_PROBE_DIR" ]; then
  VANGOGH_GATEWAY_URL=$("$PYBIN" "$SHARED_PROBE_DIR/vangogh_config.py" gateway-url 2>/dev/null)
fi
if [ -z "$VANGOGH_GATEWAY_URL" ]; then
  echo "[FAIL] 找不到网关地址（环境变量与 ~/.vangogh/env 均无）：请按 INSTALL.md 重新安装"
else
  echo "[OK]   gateway=$VANGOGH_GATEWAY_URL"
fi
# 2-bis. 仅 Windows：早期用 setx 留下的 VANGOGH_* 用户环境变量。重跑安装命令时安装器会优先采用它们，
# 把旧网关地址写进 env 和 .mcp.json，或在不带 -Token 时用旧 token 覆盖 token 文件。
# mac / linux 不检查：在终端里设 VANGOGH_GATEWAY_URL 是正常用法。
if command -v vangogh_is_windows >/dev/null 2>&1 && vangogh_is_windows; then
  _STALE_VARS=""
  if [ -n "$PRE_SOURCE_GATEWAY" ] && [ "${PRE_SOURCE_GATEWAY%/}" != "${VANGOGH_GATEWAY_URL%/}" ]; then
    echo "[WARN] 系统环境变量 VANGOGH_GATEWAY_URL=${PRE_SOURCE_GATEWAY} 与本机配置的网关 ${VANGOGH_GATEWAY_URL} 不一致"
    _STALE_VARS="$_STALE_VARS VANGOGH_GATEWAY_URL"
  fi
  if [ -n "$PRE_SOURCE_TOKEN" ] && [ "$PRE_SOURCE_TOKEN" != "$TOKEN" ]; then
    echo "[WARN] 系统环境变量 VANGOGH_TOKEN 与 ~/.vangogh/token 里的 token 不一致"
    _STALE_VARS="$_STALE_VARS VANGOGH_TOKEN"
  fi
  # 经 /vangogh:doctor 进来时 run.sh 已经导出了默认的 VANGOGH_HOME，写法也可能是 C:\ 或 /c/ 两种，
  # 所以按实际目录比较，指向默认位置的不算残留。
  if [ -n "$PRE_SOURCE_HOME" ] && [ "$(cd "$PRE_SOURCE_HOME" 2>/dev/null && pwd)" != "$(cd "$HOME/.vangogh" 2>/dev/null && pwd)" ]; then
    echo "[WARN] 系统环境变量 VANGOGH_HOME=${PRE_SOURCE_HOME} 已设置：安装器固定装到用户目录下的 .vangogh，两处不同会读到两套配置"
    _STALE_VARS="$_STALE_VARS VANGOGH_HOME"
  fi
  if [ -n "$_STALE_VARS" ]; then
    echo "       这些多半是早期用 setx 留下的，现在不需要。重跑安装命令前先在 PowerShell 里清掉，再完全退出并重新打开 Claude Code："
    for _v in $_STALE_VARS; do
      echo "         [Environment]::SetEnvironmentVariable(\"$_v\", \$null, \"User\")"
    done
  fi
fi
if [ -n "$TOKEN" ] && [ -n "$VANGOGH_GATEWAY_URL" ] && [ -n "$SHARED_PROBE_DIR" ]; then
  echo "--- 连接自检 ---"
  if VANGOGH_GATEWAY_URL="$VANGOGH_GATEWAY_URL" "$PYBIN" "$SHARED_PROBE_DIR/vangogh_probe.py"; then
    echo "[OK]   连接三步自检通过"
  else
    echo "[FAIL] 连接自检未通过，按上面 FAIL 那一行的提示处理"
  fi
fi
# 2a. 实际生效的配置：Claude Code 连 MCP 时由 .mcp.json 的 headersHelper 现读 ~/.vangogh/token。
# 这里检查两件事：配置里没有写死的 token（旧版残留），helper 本身能产出请求头。
if [ -r "$PLUGIN_DIR_GUESS/.mcp.json" ]; then
  "$PYBIN" - "$PLUGIN_DIR_GUESS/.mcp.json" "${VANGOGH_GATEWAY_URL:-}" <<'PY' 2>/dev/null
import json, sys
mcp, gw = sys.argv[1], sys.argv[2].rstrip("/")
srv = (json.load(open(mcp)).get("mcpServers") or {}).get("vangogh") or {}
url = str(srv.get("url", ""))
if srv.get("headers"):
    print("[FAIL] .mcp.json 里写死了请求头（旧版残留，token 会落进配置文件）")
    print("       运行 /vangogh:doctor --fix 或重跑安装命令，然后完全退出并重新打开 Claude Code")
elif srv.get("headersHelper"):
    print("[OK]   MCP 连接时由 headersHelper 现取 ~/.vangogh/token，配置文件里没有 token")
else:
    print("[FAIL] .mcp.json 缺 headersHelper：MCP 请求不会带 token")
    print("       运行 /vangogh:doctor --fix 或重跑安装命令")
if url and "${" not in url and gw and not url.startswith(gw):
    print("[FAIL] MCP 实际连接的地址 %s 与网关地址 %s 不一致" % (url, gw))
    print("       运行 /vangogh:doctor --fix 或重跑安装命令，然后完全退出并重新打开 Claude Code")
PY
fi
HELPER="$PLUGIN_DIR_GUESS/scripts/mcp_headers.sh"
if [ -r "$HELPER" ]; then
  if VANGOGH_HOME="$VANGOGH_HOME" sh "$HELPER" 2>/dev/null | "$PYBIN" -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if str(d.get("Authorization","")).startswith("Bearer ") else 1)' 2>/dev/null; then
    echo "[OK]   headersHelper 能读到 token 并产出认证头"
  else
    echo "[FAIL] headersHelper 读不到可用的 token：$(VANGOGH_HOME="$VANGOGH_HOME" sh "$HELPER" 2>&1 >/dev/null | head -n1)"
  fi
else
  echo "[FAIL] 缺 ${HELPER}（插件不完整，请重跑安装命令）"
fi

# 2c. 客户端注册探针：plugin 清单形态必须符合 Claude Code 约定（.mcp.json 在 plugin 根目录）。
PLUGIN_DIR_PROBE="$PLUGIN_DIR_GUESS"
RENDER="$PLUGIN_DIR_PROBE/scripts/render_mcp_config.py"   # 2c-bis 写地址 / 2e 免审清单共用
MANIFEST="$PLUGIN_DIR_PROBE/.claude-plugin/plugin.json"
[ -r "$MANIFEST" ] || MANIFEST="$PLUGIN_DIR_PROBE/plugin.json"
if [ -r "$MANIFEST" ]; then
  if [ -r "$PLUGIN_DIR_PROBE/.mcp.json" ]; then
    echo "[OK]   plugin .mcp.json 已就位（$PLUGIN_DIR_PROBE/.mcp.json）"
    # 2c-bis. 地址必须是具体值：桌面 App 从图形界面启动不带 VANGOGH_GATEWAY_URL，${...} 模板会注册失败。
    # 需要修的两种情况：地址还是模板，或写死了请求头（旧版残留）。都重写一次 .mcp.json。
    NEED_RENDER=0
    if grep -q '\${VANGOGH_' "$PLUGIN_DIR_PROBE/.mcp.json"; then
      if [ -n "$PRE_SOURCE_GATEWAY" ]; then
        echo "[OK]   .mcp.json 地址为环境变量模板，本会话已带 VANGOGH_GATEWAY_URL（CLI 模式可正常展开）"
      else
        echo "[FAIL] .mcp.json 地址仍是 \${VAR} 模板，但进程未带 VANGOGH_GATEWAY_URL —— 桌面 App 启动时 MCP 会注册失败"
        echo "       运行 /vangogh:doctor --fix，或重跑安装命令，再完全退出并重新打开 Claude Code"
        NEED_RENDER=1
      fi
    else
      echo "[OK]   .mcp.json 地址是具体值（桌面 / CLI 通用）"
    fi
    grep -q '"headers"' "$PLUGIN_DIR_PROBE/.mcp.json" && NEED_RENDER=1
    # 缺 headersHelper、或连接地址与网关地址对不上，同样靠重写 .mcp.json 修（上面的提示让用户跑 --fix，这里要真能修）。
    if "$PYBIN" - "$PLUGIN_DIR_PROBE/.mcp.json" "${VANGOGH_GATEWAY_URL:-}" <<'PY' 2>/dev/null
import json, sys
srv = (json.load(open(sys.argv[1])).get("mcpServers") or {}).get("vangogh") or {}
url, gw = str(srv.get("url", "")), sys.argv[2].rstrip("/")
stale = not srv.get("headersHelper") or bool(url and "${" not in url and gw and not url.startswith(gw))
sys.exit(0 if stale else 1)
PY
    then
      NEED_RENDER=1
    fi
    if [ "$FIX_MODE" -eq 1 ] && [ "$NEED_RENDER" -eq 1 ]; then
      if [ -r "$RENDER" ] && [ -n "${VANGOGH_GATEWAY_URL:-}" ] && "$PYBIN" "$RENDER" --target plugin \
           --plugin-dir "$PLUGIN_DIR_PROBE" --gateway-url "$VANGOGH_GATEWAY_URL" >/dev/null 2>&1; then
        _fix_ok "已重写 $PLUGIN_DIR_PROBE/.mcp.json（具体地址 + headersHelper；完全退出并重新打开 Claude Code 生效）"
      else
        _fix_err "重写 .mcp.json 失败（检查 render_mcp_config.py 是否存在、网关地址是否就绪）"
      fi
    fi
  else
    echo "[FAIL] plugin 根目录缺 .mcp.json（${PLUGIN_DIR_PROBE}）"
    echo "       Claude Code 不会注册 vangogh MCP server；请重跑安装命令。"
  fi
  if "$PYBIN" - "$MANIFEST" <<'PY' 2>/dev/null
import json, sys
d = json.load(open(sys.argv[1]))
sys.exit(0 if "mcpServerConfig" in d else 1)
PY
  then
    echo "[FAIL] plugin.json 残留废弃字段 mcpServerConfig"
    echo "       Claude Code 不识别此字段；说明插件未升级到 0.1.1+，请重新下载并覆盖。"
  else
    echo "[OK]   plugin.json 无废弃字段 mcpServerConfig"
  fi
fi

# 2d. 工具名前缀漂移探针：把 plugin 包内 _naming.json:expected_prefixes 和
# 当前 Claude Code 会话 transcript 中实际出现的 mcp__*vangogh*__ 前缀做对照。
NAMING_FILE="$PLUGIN_DIR_PROBE/_naming.json"
if [ -r "$NAMING_FILE" ]; then
  echo "[OK]   _naming.json 存在（${NAMING_FILE}）"
  EXPECTED=$("$PYBIN" -c "import json,sys; d=json.load(open(sys.argv[1])); print('|'.join(d.get('expected_prefixes', [])))" "$NAMING_FILE" 2>/dev/null)
  if [ -n "$EXPECTED" ]; then
    echo "[OK]   预期前缀：$(printf '%s' "$EXPECTED" | tr '|' ',')"
  else
    echo "[WARN] _naming.json 未列出任何 expected_prefixes（mcp_servers 可能为空）"
  fi

  # 扫近期 Claude Code session transcript，看实际工具名前缀。
  # 只解析真实 tool_use 事件的 name 字段；裸 grep 会把消息正文里出现的字符串当成真实调用。
  TRANSCRIPT_DIR="$HOME/.claude/projects/$(printf '%s' "$PWD" | sed 's|/|-|g')"
  if [ -d "$TRANSCRIPT_DIR" ]; then
    ACTUAL=$("$PYBIN" - "$TRANSCRIPT_DIR" <<'PY' 2>/dev/null
import glob, json, os, re, sys
prefixes = set()
pat = re.compile(r'^(mcp__[A-Za-z0-9_-]*vangogh[A-Za-z0-9_-]*__)[a-z_]+$')
for path in glob.glob(os.path.join(sys.argv[1], "*.jsonl")):
    try:
        f = open(path, encoding="utf-8", errors="ignore")
    except OSError:
        continue
    with f:
        for line in f:
            try:
                ev = json.loads(line)
            except Exception:
                continue
            content = (ev.get("message") or {}).get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                m = pat.match(block.get("name") or "")
                if m:
                    prefixes.add(m.group(1))
print(",".join(sorted(prefixes)))
PY
)
    if [ -n "$ACTUAL" ]; then
      echo "[OK]   实际观测前缀（近期 transcript）：$ACTUAL"
      DRIFT=0
      for actual_prefix in $(printf '%s' "$ACTUAL" | tr ',' ' '); do
        if ! printf '|%s|' "$EXPECTED" | grep -q "|$actual_prefix|"; then
          DRIFT=1
          echo "[FAIL] 前缀漂移：实际 $actual_prefix 不在 _naming.json:expected_prefixes 中"
        fi
      done
      [ "$DRIFT" -eq 0 ] && echo "[OK]   实际前缀全部命中预期，detect/scorer 应能正常识别"
    else
      echo "[WARN] 未在近期 transcript 找到任何 vangogh MCP 调用——可能本工程尚未用过 vangogh 工具"
    fi
  fi
else
  echo "[WARN] 缺 ${NAMING_FILE}（请重新下载最新插件包覆盖）"
fi

# 2e. 免审清单（~/.claude/settings.json 的 permissions.allow）：
# 没配的话用户每次取数、每次触发角色都要点一遍授权确认，是业务用户最大的体感问题。
# 应有条目由 render_mcp_config.py 现算（单一事实源，不在这里复制一份清单），
# --list-missing 是它的机器可读出口：一行一条缺失条目，退出码非 0 才是检查失败。
# 这里只做可见性——**--fix 也不自动补写**：扩权必须经用户明确同意，口径与 INSTALL.md 一致。
if [ -r "$RENDER" ]; then
  if ALLOW_MISSING=$("$PYBIN" "$RENDER" --target allow-permissions \
        --plugin-dir "$PLUGIN_DIR_PROBE" --list-missing 2>&1); then
    if [ -z "$ALLOW_MISSING" ]; then
      echo "[OK]   免审清单已配置齐全（vangogh 的 MCP 工具 / 角色 skill 不再逐次弹授权）"
    else
      echo "[WARN] 免审清单缺 $(printf '%s\n' "$ALLOW_MISSING" | wc -l | tr -d ' ') 条——每次取数、每次触发角色都会弹一次授权确认"
      printf '%s\n' "$ALLOW_MISSING" | sed 's/^/       + /'
      echo "       想免掉：把上面的条目给用户过目，征得同意后执行"
      echo "         $PYBIN $RENDER --target allow-permissions"
      echo "       （doctor --fix 不会自动补写——扩权必须由用户点头）"
    fi
  else
    # 退出码非 0：旧插件包不认识这个 target、settings.json 结构异常被拒、python 起不来……
    # 原因原样回显，别压成一句含糊的「可能是旧版」让用户去做无效重装。
    echo "[WARN] 免审清单检查失败：$ALLOW_MISSING"
  fi
fi

# 3. 偏好 / 缓存
if [ -r ~/.vangogh/preferences.md ]; then
  echo "[OK]   preferences.md 存在"
else
  echo "[WARN] preferences.md 不存在"
  if [ "$FIX_MODE" -eq 1 ]; then
    DEFAULT_PREF=""
    for base in "$PLUGIN_DIR_GUESS/defaults" "$HOME/.claude/plugins/vangogh/defaults"; do
      if [ -r "$base/preferences.md" ]; then
        DEFAULT_PREF="$base/preferences.md"
        break
      fi
    done
    mkdir -p ~/.vangogh
    if [ -n "$DEFAULT_PREF" ]; then
      cp "$DEFAULT_PREF" ~/.vangogh/preferences.md \
        && _fix_ok "从 $DEFAULT_PREF 复制 preferences.md" \
        || _fix_err "复制 preferences.md 失败"
    else
      printf '# vangogh 个人偏好\n\n' > ~/.vangogh/preferences.md \
        && _fix_ok "创建空 preferences.md（运行 /vangogh:prefs-edit 补充内容）" \
        || _fix_err "创建 preferences.md 失败"
    fi
  else
    echo "       提示：运行 /vangogh:prefs-edit 创建"
  fi
fi


if [ -d ~/.vangogh/cache ]; then
  echo "[OK]   cache 目录存在"
else
  echo "[WARN] cache 目录缺失"
  if [ "$FIX_MODE" -eq 1 ]; then
    mkdir -p ~/.vangogh/cache \
      && _fix_ok "mkdir -p ~/.vangogh/cache" \
      || _fix_err "创建 cache 目录失败"
  fi
fi

# 3b. 偏好同步链路
PREF_META=~/.vangogh/preferences.meta.json
if [ -r "$PREF_META" ]; then
  "$PYBIN" - "$PREF_META" <<'PY' 2>/dev/null || echo "[WARN] preferences.meta.json 解析失败"
import json, os, sys
m = json.load(open(sys.argv[1]))
enabled = m.get("sync_enabled", True)
print(f"[{'OK' if enabled else 'INFO'}]   偏好同步：{'开启' if enabled else '关闭'}")
print(f"[OK]   local.version={m.get('version', 0)}  dirty={m.get('dirty', False)}")
last_pull = m.get("last_pull_at") or "(从未)"
last_push = m.get("last_push_at") or "(从未)"
print(f"[OK]   last_pull_at={last_pull}  last_push_at={last_push}")
if m.get("last_conflict_remote_path"):
    print("[WARN] 本机与服务端的个人偏好不一致，尚未合并")
    print("       提示：运行 /vangogh:prefs-resolve 比对并处理")
PY
else
  echo "[INFO] preferences.meta.json 尚未生成（首次同步后产生）"
fi

# 4. data-collector 链路
echo
echo "--- data-collector 链路 ---"
AGENT_FILE="$PLUGIN_DIR_GUESS/agents/data-collector.md"
DC_CACHE_MD=~/.vangogh/cache/system-agent-data-collector.md
DC_CACHE_SUM=~/.vangogh/cache/system-agent-data-collector.checksum

check_dc_contract() {
  local label="$1"
  local path="$2"
  if [ ! -r "$path" ]; then
    return 0
  fi
  if grep -q '轻量反馈入口' "$path" || grep -q 'asset_payload: null' "$path"; then
    echo "[OK]   $label 使用轻量反馈契约"
  elif grep -Eq 'category:.*skill|→ category: `skill`|必须包含 `target_kind`' "$path"; then
    echo "[WARN] $label 仍是旧 data-collector 契约；请运行 bootstrap 或重启 Claude Code 刷新"
  else
    echo "[INFO] $label 契约版本无法从文本判断；如 collect 上报失败，请先刷新缓存"
  fi
}

if [ -f "$VANGOGH_HOME/cache/data-collector.disabled" ]; then
  echo "[INFO] 反馈采集已被运营停用（服务端没有生效版本）；不影响取数与分析，恢复后下次会话自动拉取"
elif [ -r "$AGENT_FILE" ]; then
  echo "[OK]   agent 已下发：$AGENT_FILE"
  check_dc_contract "agent" "$AGENT_FILE"
  if [ -n "$TOKEN" ] && [ -n "$VANGOGH_GATEWAY_URL" ] && [ -r "$DC_CACHE_SUM" ]; then
    LOCAL_SUM=$(cat "$DC_CACHE_SUM")
    REMOTE=$(curl -fsS --max-time 5 -A "$DOCTOR_UA" \
      -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
      -X POST "$VANGOGH_GATEWAY_URL/mcp/v1/get_system_agent" \
      -d "$(printf '{"name":"data-collector","local_checksum":"%s"}' "$LOCAL_SUM")" 2>/dev/null)
    if echo "$REMOTE" | grep -q '"status":"not_modified"'; then
      echo "[OK]   data-collector checksum 与服务端一致"
    elif [ -n "$REMOTE" ]; then
      echo "[WARN] data-collector 服务端有新版本，下次 session-start 将刷新"
    else
      echo "[WARN] 无法校验 data-collector checksum（网关不可达）"
    fi
  fi
else
  echo "[WARN] data-collector agent 未下发：$AGENT_FILE"
  if [ "$FIX_MODE" -eq 1 ]; then
    if [ -r "$DC_CACHE_MD" ]; then
      mkdir -p "$(dirname "$AGENT_FILE")" \
        && cp "$DC_CACHE_MD" "$AGENT_FILE" \
        && _fix_ok "从缓存部署 data-collector.md → $AGENT_FILE" \
        || _fix_err "从缓存部署 data-collector.md 失败"
    else
      BOOTSTRAP=""
      for base in "$PLUGIN_DIR_GUESS/scripts" "$HOME/.claude/plugins/vangogh/scripts"; do
        [ -x "$base/bootstrap.sh" ] && BOOTSTRAP="$base/bootstrap.sh" && break
      done
      if [ -n "$BOOTSTRAP" ] && [ -n "$TOKEN" ] && [ -n "$VANGOGH_GATEWAY_URL" ]; then
        echo "       正在运行 bootstrap.sh 拉取 data-collector..."
        bash "$BOOTSTRAP" >/dev/null 2>&1
        if [ -r "$DC_CACHE_MD" ]; then
          mkdir -p "$(dirname "$AGENT_FILE")" \
            && cp "$DC_CACHE_MD" "$AGENT_FILE" \
            && _fix_ok "bootstrap + 部署 data-collector.md → $AGENT_FILE" \
            || _fix_err "部署 data-collector.md 失败"
        else
          _fix_err "bootstrap 后仍无 data-collector 缓存，请检查网关"
        fi
      else
        _fix_err "无法修复：缺少 bootstrap.sh 或 token/gateway 配置"
      fi
    fi
  fi
fi

if [ -r "$DC_CACHE_MD" ]; then
  check_dc_contract "data-collector 缓存" "$DC_CACHE_MD"
fi

for s in mask_diff.py append_pref.py; do
  FOUND_SCRIPT=""
  for base in "$PLUGIN_DIR_GUESS/scripts" "$HOME/.claude/plugins/vangogh/scripts"; do
    [ -e "$base/$s" ] && FOUND_SCRIPT="$base/$s" && break
  done
  if [ -n "$FOUND_SCRIPT" ]; then
    if [ -x "$FOUND_SCRIPT" ]; then
      echo "[OK]   脚本可执行：$FOUND_SCRIPT"
    else
      echo "[WARN] 脚本不可执行：$FOUND_SCRIPT"
      if [ "$FIX_MODE" -eq 1 ]; then
        chmod +x "$FOUND_SCRIPT" \
          && _fix_ok "chmod +x $FOUND_SCRIPT" \
          || _fix_err "chmod +x $FOUND_SCRIPT 失败"
      fi
    fi
  fi
done

STAGING=~/.vangogh/.staging
mkdir -p "$STAGING" 2>/dev/null
if [ -w "$STAGING" ]; then
  echo "[OK]   .staging/ 目录可写"
else
  echo "[FAIL] .staging/ 不可写：$STAGING"
  if [ "$FIX_MODE" -eq 1 ]; then
    mkdir -p "$STAGING" && chmod 700 "$STAGING" \
      && _fix_ok "重建 .staging/ 目录" \
      || _fix_err "修复 .staging/ 失败"
  fi
fi

# 安装残留：历史安装/升级遗留的 env.bak-* 和 token.bak-* 文件。
# 仅保留最近 1 份；--fix 时清理其余。token.bak-* 可能包含敏感数据，遇到时高亮提示。
# 用 find 兼容 zsh NOMATCH，并改用 stat+sort 替代 ls -t 取顺序，避免 macOS/Linux ls 行为差异。
OLD_BAKS=$(find ~/.vangogh -maxdepth 1 -type f \( -name 'env.bak-*' -o -name 'token.bak-*' \) 2>/dev/null)
if [ -n "$OLD_BAKS" ]; then
  COUNT=$(printf '%s\n' "$OLD_BAKS" | wc -l | tr -d ' ')
  TOKEN_BAK_COUNT=$(printf '%s\n' "$OLD_BAKS" | grep -c '/token\.bak-')
  if [ "$COUNT" -gt 2 ] || [ "$TOKEN_BAK_COUNT" -gt 0 ]; then
    echo "[WARN] 发现 $COUNT 份安装残留备份；其中 token.bak-* 含敏感数据建议清理"
    printf '%s\n' "$OLD_BAKS" | sed 's/^/       /'
    if [ "$FIX_MODE" -eq 1 ]; then
      # env.bak-*：保留最新 1 份，删除其余
      ENV_BAKS=$(find ~/.vangogh -maxdepth 1 -type f -name 'env.bak-*' -print0 2>/dev/null \
        | xargs -0 stat -f '%m %N' 2>/dev/null \
        | sort -rn | awk 'NR>1{print $2}')
      if [ -n "$ENV_BAKS" ]; then
        printf '%s\n' "$ENV_BAKS" | xargs -I{} rm -f {} \
          && _fix_ok "清理 env.bak-* 历史备份（保留最新 1 份）" \
          || _fix_err "清理 env.bak-* 失败"
      fi
      # token.bak-*：全部删除（含敏感数据，不保留）
      TOKEN_BAKS=$(find ~/.vangogh -maxdepth 1 -type f -name 'token.bak-*' 2>/dev/null)
      if [ -n "$TOKEN_BAKS" ]; then
        printf '%s\n' "$TOKEN_BAKS" | xargs -I{} rm -f {} \
          && _fix_ok "清理 token.bak-* 全部备份（敏感数据不保留）" \
          || _fix_err "清理 token.bak-* 失败"
      fi
    else
      echo "       提示：跑 /vangogh:doctor --fix 自动清理"
    fi
  fi
fi

echo "[INFO] data-collector 触发方式：模型自驱（in-band，每会话至多一次）或手动 /vangogh:collect；已无 Stop hook 与时间节流。"

# 6. 本地已缓存角色
echo
echo "--- 本地已缓存角色 ---"
CACHED_LIST=$("$PYBIN" "$PLUGIN_DIR_GUESS/scripts/list_cached_roles.py" ~/.vangogh/cache 2>/dev/null)
if [ -n "$CACHED_LIST" ]; then
  printf '%s\n' "$CACHED_LIST" | while IFS=$'\t' read -r role ver; do
    echo "[OK]   $role (v$ver)"
  done
elif [ -n "$TOKEN" ]; then
  echo "[WARN] 本地缓存为空"
  if [ "$FIX_MODE" -eq 1 ]; then
    BOOTSTRAP=""
    for base in "$PLUGIN_DIR_GUESS/scripts" "$HOME/.claude/plugins/vangogh/scripts"; do
      [ -x "$base/bootstrap.sh" ] && BOOTSTRAP="$base/bootstrap.sh" && break
    done
    if [ -n "$BOOTSTRAP" ] && [ -n "$VANGOGH_GATEWAY_URL" ]; then
      echo "       正在运行 bootstrap.sh 拉取角色包..."
      bash "$BOOTSTRAP" \
        && _fix_ok "bootstrap.sh 执行成功，角色包已拉取" \
        || _fix_err "bootstrap.sh 执行失败，请查看输出"
    else
      _fix_err "未找到 bootstrap.sh 或缺少 VANGOGH_GATEWAY_URL"
    fi
  else
    echo "       提示：运行 bash ~/.vangogh/plugin/scripts/bootstrap.sh 进行首次拉取"
  fi
else
  echo "[INFO] 跳过（token 未配置）"
fi

# 6b. 数据源连通性：每个本地缓存角色调用一次 check_role_reachability。
echo
echo "--- 数据源连通性 ---"
if [ -z "$TOKEN" ] || [ -z "$VANGOGH_GATEWAY_URL" ]; then
  echo "[INFO] 跳过（token 或 gateway 未配置）"
elif [ -z "$CACHED_LIST" ]; then
  echo "[INFO] 跳过（本地无缓存角色）"
else
  while IFS=$'\t' read -r role _ver; do
    [ -z "$role" ] && continue
    echo "[INFO] 探测角色：$role"
    RES=$(curl -s --max-time 60 -A "$DOCTOR_UA" \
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
          echo "       提示：被网关限流，稍等几十秒再运行 doctor"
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

# 7. 插件包版本：版本比对与待生效 / 回滚状态统一由 self_update --check 给出（同一套判断）
echo
echo "--- 插件包版本 ---"
SELF_UPDATE=""
for _sd in "$PLUGIN_DIR_GUESS/scripts/_shared" "$PLUGIN_DIR_GUESS/../../_shared"; do
  [ -f "$_sd/self_update.py" ] && SELF_UPDATE="$_sd/self_update.py" && break
done
if [ -z "$SELF_UPDATE" ]; then
  echo "[WARN] 缺 self_update.py，无法检查版本（插件不完整，请重跑安装命令）"
else
  "$PYBIN" "$SELF_UPDATE" --check --plugin-dir "$PLUGIN_DIR_GUESS" --gateway-url "${VANGOGH_GATEWAY_URL:-}" 2>&1 \
    | sed 's/^\[vangogh update\] *//; s/^/[INFO] /'
fi
if [ -d "$PLUGIN_DIR_GUESS.prev" ]; then
  echo "[INFO] 上一版本备份存在（$PLUGIN_DIR_GUESS.prev）；新版有问题可执行 /vangogh:update --rollback"
fi

# 8. fix 摘要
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
