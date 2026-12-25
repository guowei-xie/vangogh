#!/usr/bin/env bash
# bootstrap.sh：拉取所有 role packs + data-collector 到 ~/.vangogh/cache/。
# 安装后首次执行可让第一个 Claude Code 会话开箱即用；session-start hook 也会调用本脚本保持缓存最新。
# 退出码：0 全部成功，1 配置缺失（无 token / 无 gateway），2 部分角色拉取失败。
set -uo pipefail

VANGOGH_HOME="${VANGOGH_HOME:-$HOME/.vangogh}"
# Claude Code 不一定从交互 shell 继承 VANGOGH_* 环境变量；自 source 持久化 env 兜底。
[ -r "$VANGOGH_HOME/env" ] && . "$VANGOGH_HOME/env"
GATEWAY_URL="${VANGOGH_GATEWAY_URL:-}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
# 角色同步的总时限（秒）。SECONDS 是 bash 内置的已运行秒数。
# 网关正常时一次请求约 0.1 秒，整轮同步不到 1 秒；这个时限只管网关慢的情况，
# 连不上的情况由下面的连接超时（CONNECT_TIMEOUT_SECONDS）更早拦住。
BOOT_STARTED=$SECONDS
BOOT_BUDGET_SECONDS="${VANGOGH_BOOT_BUDGET_SECONDS:-10}"
# 建立连接的时限（秒）：断网、没连 VPN 时几秒内放弃并改用本地缓存，不让会话启动一直等。
CONNECT_TIMEOUT_SECONDS="${VANGOGH_CONNECT_TIMEOUT_SECONDS:-3}"
# 还剩多少秒；用它压单个请求的超时，免得「时限前最后放行的那个请求」自己再跑满 30 秒。
budget_left() { echo $(( BOOT_BUDGET_SECONDS - (SECONDS - BOOT_STARTED) )); }
# budget_timeout <上限>：取「上限」和「剩余时间」里小的那个，至少 3 秒
budget_timeout() {
  local cap="$1" left
  left=$(budget_left)
  (( left < cap )) && cap=$left
  (( cap < 3 )) && cap=3
  echo "$cap"
}
DEFAULT_PREFS="$SCRIPT_DIR/../defaults/preferences.md"

# Windows 编码兼容层：mac/linux 下 vangogh_detect_python 退化为 python3、vangogh_python_env 为 no-op。
# 双候选寻址沿用 _shared 同步约定（构建脚本会把 plugins/_shared 同步到 scripts/_shared）。
for _wc in "$SCRIPT_DIR/_shared/windows_compat.sh" "$SCRIPT_DIR/../../../_shared/windows_compat.sh"; do
  [[ -r "$_wc" ]] && . "$_wc" && break
done
if command -v vangogh_detect_python >/dev/null 2>&1; then
  PYBIN=$(vangogh_detect_python) || { printf '%s\n' "[FAIL] 未找到可用 Python 解释器" >&2; exit 1; }
  vangogh_python_env
else
  PYBIN="python3"
fi
# 兜底：windows_compat 未加载时 PYBIN 退化为 python3；若它根本不可执行，早退而非后续静默失败。
if ! command -v "$PYBIN" >/dev/null 2>&1; then
  printf '%s\n' "[vangogh bootstrap] Python 解释器不可用：${PYBIN}，跳过预热" >&2
  exit 1
fi


emit() { printf '%s\n' "$1" >&2; }

SHARED_DIR=""
for cand in "$SCRIPT_DIR/_shared" "$SCRIPT_DIR/../../../_shared"; do
  if [[ -f "$cand/vangogh_config.py" ]]; then SHARED_DIR="$cand"; break; fi
done
# 网关地址统一走 vangogh_config（env 没 source 到时从 ~/.vangogh/env 字面值兜底、规整格式）；
# UA 带真实插件版本。两样一次 python 调用取完，会话启动链上少起一个解释器。
UA="vangogh-bootstrap/dev"
if [[ -n "$SHARED_DIR" ]]; then
  _cfg_out=$("$PYBIN" - "$SHARED_DIR" "$SCRIPT_DIR/.." 2>/dev/null <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from vangogh_config import resolve_gateway_url
from vangogh_version import user_agent
print(resolve_gateway_url())
print(user_agent("bootstrap", Path(sys.argv[2])))
PY
)
  _cfg_gw="${_cfg_out%%$'\n'*}"
  [[ -n "$_cfg_gw" ]] && GATEWAY_URL="$_cfg_gw"
  [[ "$_cfg_out" == *$'\n'* && -n "${_cfg_out#*$'\n'}" ]] && UA="${_cfg_out#*$'\n'}"
fi

# 角色编码会拼进缓存文件名：只接受字母数字和 . _ -（与 _shared/vangogh_ids.py 同一规则）
valid_id() { [[ "$1" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$ ]]; }

ensure_default_preferences() {
  local prefs_file="$VANGOGH_HOME/preferences.md"
  [[ -e "$prefs_file" ]] && return 0
  [[ -r "$DEFAULT_PREFS" ]] || return 0
  mkdir -p "$VANGOGH_HOME"
  if install -m 600 "$DEFAULT_PREFS" "$prefs_file" 2>/dev/null; then
    emit "[vangogh bootstrap] 已创建默认本地偏好：$prefs_file"
  else
    cp "$DEFAULT_PREFS" "$prefs_file" 2>/dev/null && chmod 600 "$prefs_file" 2>/dev/null || true
    [[ -r "$prefs_file" ]] && emit "[vangogh bootstrap] 已创建默认本地偏好：$prefs_file"
  fi
}

# 成功时输出响应体，失败时输出空串。最近一次 list_role_packs 的结果分类写进
# $VANGOGH_HOME/cache/gateway-status（ok / auth / rate_limited / network / http_<码>），
# 会话启动钩子据此给出对症提示，而不是一律说「网关不可达」。
GATEWAY_STATUS_FILE="$VANGOGH_HOME/cache/gateway-status"
# 原始调用：输出「响应体 换行 HTTP 状态码」，失败时也带状态码（调用方要分辨 404 等情况时用它）
gateway_post() {
  local endpoint="$1" data="$2" timeout="${3:-10}"
  curl -sS --connect-timeout "$CONNECT_TIMEOUT_SECONDS" --max-time "$timeout" -w $'\n%{http_code}' -A "$UA" \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -X POST "$GATEWAY_URL/mcp/v1/$endpoint" -d "$data" 2>/dev/null
}

gateway_curl() {
  local endpoint="$1" out code body kind
  out=$(gateway_post "$@")
  code="${out##*$'\n'}"
  body="${out%$'\n'*}"
  case "$code" in
    2??)     kind="ok" ;;
    401)     kind="auth" ;;   # 403 是角色/表权限问题，不是 token 失效
    429)     kind="rate_limited" ;;
    000|"")  kind="network" ;;
    *)       kind="http_$code" ;;
  esac
  if [[ "$endpoint" == "list_role_packs" ]]; then
    printf '%s\n' "$kind" > "$GATEWAY_STATUS_FILE" 2>/dev/null || true
  fi
  [[ "$kind" == "ok" ]] && printf '%s' "$body" || echo ""
}

count_cached_roles() {
  shopt -s nullglob
  local files=("$VANGOGH_HOME/cache/"*.json)
  shopt -u nullglob
  echo "${#files[@]}"
}

mkdir -p "$VANGOGH_HOME/cache"
# data-collector 写候选靠 .staging/ 兜底；首装时不存在就会导致第一条候选丢失。
mkdir -p "$VANGOGH_HOME/.staging" && chmod 700 "$VANGOGH_HOME/.staging" 2>/dev/null || true
ensure_default_preferences

# data-collector §输出契约：staging 下的 <batch_id>.json 仅作失败重试缓冲；happy path 已立删。
# 仍有残留多半是 client 异常退出 / 网络卡死遗留；这里兜底回收 >7 天的孤儿。
# 只动顶层的批次文件：以前递归删，会把已下载待换上的插件包里「7 天没改过的文件」一并删掉
# （打包保留了源文件时间戳），连 ready 标记也会被删。插件包的旧目录由 self_update 持锁清理。
find "$VANGOGH_HOME/.staging" -maxdepth 1 -type f -name '*.json' ! -name '*.ready.json' ! -name 'skip-*.json' \
  -mtime +7 -delete 2>/dev/null || true
# 采集草稿（未脱敏原文）正常情况下脚本读完即删；留下来的是中途失败的，隔天就清。
find "$VANGOGH_HOME/.staging" -maxdepth 1 -type f -name 'draft-*' -mtime +1 -delete 2>/dev/null || true

TOKEN=""
[[ -r "$VANGOGH_HOME/token" ]] && TOKEN=$(cat "$VANGOGH_HOME/token")

if [[ -z "$TOKEN" ]]; then
  emit "[vangogh bootstrap] 未配置 token，跳过预热（请先运行 /vangogh:token-set <token>）"
  exit 1
fi

if [[ -z "$GATEWAY_URL" ]]; then
  emit "[vangogh bootstrap] 未设置 VANGOGH_GATEWAY_URL，跳过预热"
  exit 1
fi

# MCP 连接配置不再在这里重写：.mcp.json 的地址由构建 / 安装器写好，token 由 headersHelper
# （scripts/mcp_headers.sh）在每次连接时从 ~/.vangogh/token 现取。
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$SCRIPT_DIR/.." 2>/dev/null && pwd)}"

prune_all_role_caches() {
  "$PYBIN" - "$VANGOGH_HOME/cache" <<'PY' 2>/dev/null || true
import glob
import os
import sys

for fname in glob.glob(os.path.join(sys.argv[1], "*.json")):
    try:
        os.remove(fname)
    except OSError:
        pass
PY
}

ROLES_JSON=$(gateway_curl "list_role_packs" '{}')

if [[ -z "$ROLES_JSON" ]]; then
  CACHED_COUNT=$(count_cached_roles)
  if [[ "$CACHED_COUNT" -gt 0 ]]; then
    emit "[vangogh bootstrap] 读取角色失败（$(cat "$GATEWAY_STATUS_FILE" 2>/dev/null)），使用本地缓存（${CACHED_COUNT} 个角色）"
    exit 0
  fi
  emit "[vangogh bootstrap] 读取角色失败（$(cat "$GATEWAY_STATUS_FILE" 2>/dev/null)），且无本地缓存"
  exit 1
fi

# 拉一次远端偏好。脚本自带 sync_enabled 开关检测、网络/冲突降级，不阻塞 bootstrap。
# 放在角色清单拉取成功之后：连不上网关时上面已经退出，不会再多等一次偏好接口的超时。
SYNC_PREF=""
[[ -n "$SHARED_DIR" && -f "$SHARED_DIR/sync_pref.py" ]] && SYNC_PREF="$SHARED_DIR/sync_pref.py"
if [[ -n "$SYNC_PREF" ]]; then
  VANGOGH_SOURCE_CLIENT="${VANGOGH_SOURCE_CLIENT:-claude}" \
    "$PYBIN" "$SYNC_PREF" pull >/dev/null 2>&1 || true
fi

if [[ "$ROLES_JSON" == "[]" ]]; then
  prune_all_role_caches
  emit "[vangogh bootstrap] 当前 token 无可用角色包，已清理本地角色缓存"
  exit 0
fi

# 版本号可能是 null（角色还没发布过版本）：按空串处理，本轮照常拉取，不能让一个角色拖垮整批。
ROLE_VERSIONS=$("$PYBIN" -c "
import json, sys
for r in json.loads(sys.argv[1]):
    if not isinstance(r, dict) or not isinstance(r.get('code'), str) or not r['code']:
        print('[vangogh bootstrap] 跳过一条没有编码的角色记录', file=sys.stderr)
        continue
    ver = r.get('current_version')
    print(r['code'] + ':' + (ver if isinstance(ver, str) else ''))
" "$ROLES_JSON" || true)

PRUNED_ROLES=$("$PYBIN" - "$VANGOGH_HOME/cache" "$ROLES_JSON" <<'PY' || true
import glob
import json
import os
import sys

cache_dir, roles_json = sys.argv[1], sys.argv[2]
remote = {r.get("code") for r in json.loads(roles_json) if isinstance(r, dict) and r.get("code")}
pruned = []
for fname in sorted(glob.glob(os.path.join(cache_dir, "*.json"))):
    try:
        with open(fname, encoding="utf-8") as handle:
            role = (json.load(handle) or {}).get("role")
    except Exception:
        continue
    if role and role not in remote:
        os.remove(fname)
        pruned.append(role)
if pruned:
    print(" ".join(pruned))
PY
)

# 一次性读取所有本地缓存版本（TSV: role<TAB>version），避免每角色 fork python
LOCAL_VERS_TSV=$("$PYBIN" "$SCRIPT_DIR/list_cached_roles.py" "$VANGOGH_HOME/cache" 2>/dev/null || true)

lookup_local_ver() {
  printf '%s\n' "$LOCAL_VERS_TSV" | awk -F'\t' -v c="$1" '$1==c {print $2; exit}'
}

FRESH_ROLES=()
UPDATED_ROLES=()
FAILED_ROLES=()
SKIPPED_ROLES=()

while IFS=: read -r code remote_ver; do
  [[ -z "$code" ]] && continue
  if ! valid_id "$code"; then
    emit "[vangogh bootstrap] 跳过编码不合规的角色：$code"
    continue
  fi
  cache_file="$VANGOGH_HOME/cache/${code}.json"
  local_ver=$(lookup_local_ver "$code")
  if [[ -n "$remote_ver" && "$remote_ver" == "$local_ver" ]]; then
    FRESH_ROLES+=("${code}(${remote_ver})")
    continue
  fi
  # 总时限：网关慢时不把会话启动钩子拖到被强行终止；超时后剩下的角色沿用本地缓存，下次再更新。
  # 剩不到 5 秒就不再发请求：发了多半超时，还会被报成「失败」。
  if (( $(budget_left) < 5 )); then
    SKIPPED_ROLES+=("$code")
    continue
  fi
  RESP=$(gateway_curl "get_role_pack" "$(printf '{"role_code":"%s"}' "$code")" "$(budget_timeout 30)")
  if [[ -n "$RESP" ]]; then
    printf '%s' "$RESP" > "$cache_file"
    if [[ -z "$remote_ver" ]]; then
      UPDATED_ROLES+=("$code")
    elif [[ -n "$local_ver" ]]; then
      UPDATED_ROLES+=("${code}(${local_ver}→${remote_ver})")
    else
      UPDATED_ROLES+=("${code}(${remote_ver})")
    fi
  else
    FAILED_ROLES+=("$code")
  fi
done <<<"$ROLE_VERSIONS"

DC_CACHE_MD="$VANGOGH_HOME/cache/system-agent-data-collector.md"
DC_CACHE_SUM="$VANGOGH_HOME/cache/system-agent-data-collector.checksum"
# 运营在后台把 data-collector 的生效版本归档 = 远程停用：网关回 404 SYSTEM_AGENT_NOT_FOUND。
# 记下这个标记，会话启动钩子据此撤掉插件里的代理文件并告诉模型别再采集。网络错误不算停用。
DC_DISABLED_MARK="$VANGOGH_HOME/cache/data-collector.disabled"
DC_LOCAL_SUM=""
[[ -r "$DC_CACHE_SUM" ]] && DC_LOCAL_SUM=$(cat "$DC_CACHE_SUM")
# 时限用完就不再问：沿用本地缓存的代理正文，下次会话再更新。
DC_OUT=""
if (( $(budget_left) > 0 )); then
  DC_OUT=$(gateway_post get_system_agent \
    "$(printf '{"name":"data-collector","local_checksum":"%s"}' "$DC_LOCAL_SUM")" "$(budget_timeout 15)")
fi
DC_CODE="${DC_OUT##*$'\n'}"
DC_RESP=""
[[ "$DC_CODE" == 2?? ]] && DC_RESP="${DC_OUT%$'\n'*}"
# gateway 不可达且本地有缓存时停留在 cached
DC_STATUS="cached"
if [[ "$DC_CODE" == "404" && "$DC_OUT" == *SYSTEM_AGENT_NOT_FOUND* ]]; then
  DC_STATUS="disabled"
  rm -f "$DC_CACHE_MD" "$DC_CACHE_SUM"
  : > "$DC_DISABLED_MARK"
elif [[ -n "$DC_RESP" ]]; then
  rm -f "$DC_DISABLED_MARK"
  DC_STATUS=$("$PYBIN" - "$DC_RESP" "$DC_CACHE_MD" "$DC_CACHE_SUM" <<'PY'
import json, sys
resp = json.loads(sys.argv[1])
cache_md, cache_sum = sys.argv[2], sys.argv[3]
status = resp.get("status")
if status == "not_modified":
    print("not_modified")
else:
    content = resp.get("content_md", "")
    checksum = resp.get("checksum", "")
    if content:
        with open(cache_md, "w") as f:
            f.write(content)
        with open(cache_sum, "w") as f:
            f.write(checksum)
        print("updated")
    else:
        print("empty")
PY
  )
elif [[ ! -r "$DC_CACHE_MD" ]]; then
  DC_STATUS="missing"
fi

SUMMARY_PARTS=()
[[ ${#UPDATED_ROLES[@]} -gt 0 ]] && SUMMARY_PARTS+=("更新 ${UPDATED_ROLES[*]}")
[[ ${#FRESH_ROLES[@]} -gt 0 ]] && SUMMARY_PARTS+=("已是最新 ${FRESH_ROLES[*]}")
[[ ${#FAILED_ROLES[@]} -gt 0 ]] && SUMMARY_PARTS+=("失败 ${FAILED_ROLES[*]}")
[[ ${#SKIPPED_ROLES[@]} -gt 0 ]] && SUMMARY_PARTS+=("网关响应慢，本次沿用本地缓存 ${SKIPPED_ROLES[*]}")
[[ -n "$PRUNED_ROLES" ]] && SUMMARY_PARTS+=("清理过期 ${PRUNED_ROLES}")
SUMMARY="[vangogh bootstrap] 角色缓存："
# bash 3.2 + set -u 下展开空数组会报 unbound，所以先判数量再循环。
if [[ ${#SUMMARY_PARTS[@]} -eq 0 ]]; then
  SUMMARY+="没有可同步的角色"
else
  _i=0
  for _part in "${SUMMARY_PARTS[@]}"; do
    (( _i > 0 )) && SUMMARY+="；"
    SUMMARY+="$_part"
    _i=$((_i + 1))
  done
fi
emit "$SUMMARY"

case "$DC_STATUS" in
  updated)      emit "[vangogh bootstrap] data-collector 已更新缓存" ;;
  not_modified) emit "[vangogh bootstrap] data-collector 缓存已是最新" ;;
  cached)       emit "[vangogh bootstrap] data-collector 网关不可达，使用本地缓存" ;;
  missing)      emit "[vangogh bootstrap] data-collector 拉取失败且无本地缓存" ;;
  empty)        emit "[vangogh bootstrap] data-collector 网关响应为空" ;;
  disabled)     emit "[vangogh bootstrap] data-collector 已被运营停用" ;;
esac

# 插件包自更新：检测新版本 → 下载校验 → 解压 staging → 预烘焙，只准备、不换目录。
# 换上由会话启动钩子在下一次新开会话时做（self_update.py --apply-if-ready），全程不提示用户：
# 多数会话与取数无关，不该为了插件更新去打断它，也不该在会话进行到一半时把插件目录换掉。
# 版本落后的用户真正用到插件时，网关会在工具返回里提示更新（gateway/client_update.py），那是兜底。
# 代价：新版要到「下一次新开会话」才换上，那个会话里钩子与 MCP 配置仍是 Claude Code 启动时
# 读入的旧版，再下一次启动才完全是新版。要立刻更新用 /vangogh:update。
# 失败一律静默回落到现有安装；VANGOGH_AUTO_UPDATE=0 可关闭自动路径（/vangogh:update 仍可手动更新）。
SELF_UPDATE=""
[[ -n "$SHARED_DIR" && -f "$SHARED_DIR/self_update.py" ]] && SELF_UPDATE="$SHARED_DIR/self_update.py"
if [[ -n "$SELF_UPDATE" && -n "$PLUGIN_ROOT" ]] && (( $(budget_left) <= 0 )); then
  : # 网关慢，时限已用完：这次不查更新，下次会话再查
elif [[ -n "$SELF_UPDATE" && -n "$PLUGIN_ROOT" ]]; then
  "$PYBIN" "$SELF_UPDATE" --prepare --kind claude \
    --plugin-dir "$PLUGIN_ROOT" --gateway-url "$GATEWAY_URL" || true
else
  emit "[vangogh] 未找到 self_update.py，跳过插件更新检查"
fi

[[ ${#FAILED_ROLES[@]} -gt 0 ]] && exit 2
exit 0
