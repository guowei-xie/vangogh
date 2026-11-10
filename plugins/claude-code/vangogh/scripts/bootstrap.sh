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
  printf '%s\n' "[vangogh bootstrap] Python 解释器不可用：$PYBIN，跳过预热" >&2
  exit 1
fi


emit() { printf '%s\n' "$1" >&2; }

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

gateway_curl() {
  local endpoint="$1" data="$2" timeout="${3:-10}"
  curl -fsS --max-time "$timeout" \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -X POST "$GATEWAY_URL/mcp/v1/$endpoint" -d "$data" 2>/dev/null || echo ""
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

# data-collector v0.1.0 §输出契约：staging 文件仅作失败重试缓冲；happy path 已立删。
# 仍有残留多半是 client 异常退出 / 网络卡死遗留；bootstrap 兜底回收 >7 天的孤儿。
find "$VANGOGH_HOME/.staging" -type f -mtime +7 -delete 2>/dev/null || true

TOKEN=""
[[ -r "$VANGOGH_HOME/token" ]] && TOKEN=$(cat "$VANGOGH_HOME/token")

if [[ -z "$TOKEN" ]]; then
  emit "[vangogh bootstrap] 未配置 token，跳过预热（请先运行 /vangogh token-set <token>）"
  exit 1
fi

if [[ -z "$GATEWAY_URL" ]]; then
  emit "[vangogh bootstrap] 未设置 VANGOGH_GATEWAY_URL，跳过预热"
  exit 1
fi

# 把真实网关 URL + token 烘焙进已安装插件的 .mcp.json，使 MCP server 不依赖启动 claude 的
# 终端是否 source 过 ~/.vangogh/env（本脚本 L9 已自 source，故 GATEWAY_URL/token 此处必定就绪）。
# 幂等：每次 SessionStart 重烘焙；插件升级会把该文件覆盖回 ${VAR} 模板，下一次会话即自愈。
# 最佳努力：失败只提示，绝不阻断 bootstrap（exit 码语义保持「角色缓存」结果）。
RENDER_MCP="$SCRIPT_DIR/render_mcp_config.py"
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$SCRIPT_DIR/.." 2>/dev/null && pwd)}"
if [[ -r "$RENDER_MCP" && -n "$PLUGIN_ROOT" && -r "$PLUGIN_ROOT/plugin.json" ]]; then
  "$PYBIN" "$RENDER_MCP" --target plugin --plugin-dir "$PLUGIN_ROOT" \
      --gateway-url "$GATEWAY_URL" --token-file "$VANGOGH_HOME/token" >/dev/null 2>&1 \
    || emit "[vangogh bootstrap] MCP 配置烘焙失败（$PLUGIN_ROOT/.mcp.json）；若新终端连不上 MCP，请运行 /vangogh:doctor --fix"
fi

# 拉一次远端偏好。脚本自带 sync_enabled 开关检测、网络/冲突降级，不阻塞 bootstrap。
SYNC_PREF=""
for cand in "$SCRIPT_DIR/_shared/sync_pref.py" "$SCRIPT_DIR/../../../_shared/sync_pref.py"; do
  if [[ -f "$cand" ]]; then SYNC_PREF="$cand"; break; fi
done
if [[ -n "$SYNC_PREF" ]]; then
  VANGOGH_SOURCE_CLIENT="${VANGOGH_SOURCE_CLIENT:-claude}" \
    "$PYBIN" "$SYNC_PREF" pull >/dev/null 2>&1 || true
fi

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
    emit "[vangogh bootstrap] 网关不可达，使用本地缓存（${CACHED_COUNT} 个角色）"
    exit 0
  fi
  emit "[vangogh bootstrap] 网关不可达或 token 无授权，且无本地缓存"
  exit 1
fi

if [[ "$ROLES_JSON" == "[]" ]]; then
  prune_all_role_caches
  emit "[vangogh bootstrap] 当前 token 无可用角色包，已清理本地角色缓存"
  exit 0
fi

ROLE_VERSIONS=$("$PYBIN" -c "
import json, sys
for r in json.loads(sys.argv[1]):
    print(r.get('code','') + ':' + r.get('current_version',''))
" "$ROLES_JSON" 2>/dev/null || true)

PRUNED_ROLES=$("$PYBIN" - "$VANGOGH_HOME/cache" "$ROLES_JSON" <<'PY' 2>/dev/null || true
import glob
import json
import os
import sys

cache_dir, roles_json = sys.argv[1], sys.argv[2]
remote = {r.get("code") for r in json.loads(roles_json) if r.get("code")}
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

while IFS=: read -r code remote_ver; do
  [[ -z "$code" ]] && continue
  cache_file="$VANGOGH_HOME/cache/${code}.json"
  local_ver=$(lookup_local_ver "$code")
  if [[ -n "$remote_ver" && "$remote_ver" == "$local_ver" ]]; then
    FRESH_ROLES+=("${code}(${remote_ver})")
    continue
  fi
  RESP=$(gateway_curl "get_role_pack" "$(printf '{"role_code":"%s"}' "$code")" 30)
  if [[ -n "$RESP" ]]; then
    printf '%s' "$RESP" > "$cache_file"
    if [[ -n "$local_ver" ]]; then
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
DC_LOCAL_SUM=""
[[ -r "$DC_CACHE_SUM" ]] && DC_LOCAL_SUM=$(cat "$DC_CACHE_SUM")
DC_RESP=$(gateway_curl "get_system_agent" \
  "$(printf '{"name":"data-collector","local_checksum":"%s"}' "$DC_LOCAL_SUM")" 15)
# gateway 不可达且本地有缓存时停留在 cached
DC_STATUS="cached"
if [[ -n "$DC_RESP" ]]; then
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

SUMMARY="[vangogh bootstrap] 角色缓存："
if [[ ${#UPDATED_ROLES[@]} -gt 0 ]]; then
  SUMMARY+="更新 ${UPDATED_ROLES[*]}"
fi
if [[ ${#FRESH_ROLES[@]} -gt 0 ]]; then
  [[ "$SUMMARY" == *"更新"* ]] && SUMMARY+="；"
  SUMMARY+="已是最新 ${FRESH_ROLES[*]}"
fi
if [[ ${#FAILED_ROLES[@]} -gt 0 ]]; then
  SUMMARY+="；失败 ${FAILED_ROLES[*]}"
fi
if [[ -n "$PRUNED_ROLES" ]]; then
  SUMMARY+="；清理过期 ${PRUNED_ROLES}"
fi
emit "$SUMMARY"

case "$DC_STATUS" in
  updated)      emit "[vangogh bootstrap] data-collector 已更新缓存" ;;
  not_modified) emit "[vangogh bootstrap] data-collector 缓存已是最新" ;;
  cached)       emit "[vangogh bootstrap] data-collector 网关不可达，使用本地缓存" ;;
  missing)      emit "[vangogh bootstrap] data-collector 拉取失败且无本地缓存" ;;
  empty)        emit "[vangogh bootstrap] data-collector 网关响应为空" ;;
esac

# 插件包自更新：检测新版本 → 下载校验 → 解压 staging → 预烘焙 → 打 ready 标记。
# 这里只「准备」，不交换目录——交换由下一次会话的 session-start.sh 最早期完成
# （--apply-if-ready），保证当前会话全程只用一份文件，不会新旧混用。
# 失败一律静默回落到现有安装；VANGOGH_AUTO_UPDATE=0 可关闭自动路径（/vangogh:update 仍可手动更新）。
SELF_UPDATE=""
for cand in "$SCRIPT_DIR/_shared/self_update.py" "$SCRIPT_DIR/../../../_shared/self_update.py"; do
  if [[ -f "$cand" ]]; then SELF_UPDATE="$cand"; break; fi
done
if [[ -n "$SELF_UPDATE" && -n "$PLUGIN_ROOT" ]]; then
  "$PYBIN" "$SELF_UPDATE" --prepare --kind claude \
    --plugin-dir "$PLUGIN_ROOT" --gateway-url "$GATEWAY_URL" || true
else
  emit "[vangogh] 未找到 self_update.py，跳过插件更新检查"
fi

[[ ${#FAILED_ROLES[@]} -gt 0 ]] && exit 2
exit 0
