#!/usr/bin/env bash
# bootstrap.sh：拉取所有 role packs + data-collector 到 ~/.vangogh/cache/。
# 安装后首次执行可让第一个 Codex 会话开箱即用；session-start hook 也会调用本脚本保持缓存最新。
# 退出码：0 全部成功，1 配置缺失（无 token / 无 gateway），2 部分角色拉取失败。
set -uo pipefail

VANGOGH_HOME="${VANGOGH_HOME:-$HOME/.vangogh}"
GATEWAY_URL="${VANGOGH_GATEWAY_URL:-}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
DEFAULT_PREFS="$SCRIPT_DIR/../defaults/preferences.md"

emit() { printf '%s\n' "$1" >&2; }

# Windows 编码兼容层：mac/linux 下 vangogh_detect_python 退化为 python3、vangogh_python_env 为 no-op。
# 双候选寻址沿用 _shared 同步约定（构建脚本会把 plugins/_shared 同步到 scripts/_shared）。
for _wc in "$SCRIPT_DIR/_shared/windows_compat.sh" "$SCRIPT_DIR/../../../_shared/windows_compat.sh"; do
  [[ -r "$_wc" ]] && . "$_wc" && break
done
if command -v vangogh_detect_python >/dev/null 2>&1; then
  PYBIN=$(vangogh_detect_python) || { emit "[FAIL] 未找到可用 Python 解释器"; exit 1; }
  vangogh_python_env
else
  PYBIN="python3"
fi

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
ensure_default_preferences

# data-collector v0.1.0 §输出契约：staging 文件仅作失败重试缓冲；happy path 已立删。
# 仍有残留多半是 client 异常退出 / 网络卡死遗留；bootstrap 兜底回收 >7 天的孤儿。
if [[ -d "$VANGOGH_HOME/.staging" ]]; then
  find "$VANGOGH_HOME/.staging" -type f -mtime +7 -delete 2>/dev/null || true
fi

TOKEN=""
[[ -r "$VANGOGH_HOME/token" ]] && TOKEN=$(cat "$VANGOGH_HOME/token")

if [[ -z "$TOKEN" ]]; then
  emit "[vangogh bootstrap] 未配置 token，跳过预热（请先写入 ~/.vangogh/token 并设置权限 600）"
  exit 1
fi

if [[ -z "$GATEWAY_URL" ]]; then
  emit "[vangogh bootstrap] 未设置 VANGOGH_GATEWAY_URL，跳过预热"
  exit 1
fi

SYNC_PREF=""
for cand in "$SCRIPT_DIR/_shared/sync_pref.py" "$SCRIPT_DIR/../../../_shared/sync_pref.py"; do
  if [[ -f "$cand" ]]; then SYNC_PREF="$cand"; break; fi
done
if [[ -n "$SYNC_PREF" ]]; then
  VANGOGH_SOURCE_CLIENT="${VANGOGH_SOURCE_CLIENT:-codex}" \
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

# 把 cache/<role>.json 里的 pack.methods[] 物化为 cache/<role>/methods/，
# agent 用 `"$PYBIN" ~/.vangogh/cache/<role>/methods/run.py <id> '<json>'` 直接执行。
SHARED_DIR=""
for cand in "$SCRIPT_DIR/_shared" "$SCRIPT_DIR/../../../_shared"; do
  if [[ -f "$cand/materialize_methods.py" ]]; then
    SHARED_DIR="$cand"
    break
  fi
done
if [[ -n "$SHARED_DIR" ]]; then
  "$PYBIN" "$SHARED_DIR/materialize_methods.py" "$VANGOGH_HOME/cache" "$SHARED_DIR" 2>/dev/null || true
fi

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

# 插件包版本检查（只通知，不自动更新）
LOCAL_PLUGIN_VER=$("$PYBIN" -c "
import json, sys
try:
    print(json.load(open(sys.argv[1]))['version'])
except:
    print('')
" "$SCRIPT_DIR/../.codex-plugin/plugin.json" 2>/dev/null || true)

if [[ -n "$LOCAL_PLUGIN_VER" && -n "$GATEWAY_URL" ]]; then
  REMOTE_PLUGIN_INFO=$(curl -fsS --max-time 5 "$GATEWAY_URL/download/codex-plugin/plugin-version.json" 2>/dev/null || true)
  if [[ -n "$REMOTE_PLUGIN_INFO" ]]; then
    REMOTE_PLUGIN_VER=$("$PYBIN" -c "
import json, sys
try:
    print(json.loads(sys.argv[1]).get('version',''))
except:
    print('')
" "$REMOTE_PLUGIN_INFO" 2>/dev/null || true)
    if [[ -n "$REMOTE_PLUGIN_VER" && "$REMOTE_PLUGIN_VER" != "$LOCAL_PLUGIN_VER" ]]; then
      emit "[vangogh] 插件包有新版本可用（当前 ${LOCAL_PLUGIN_VER} → 最新 ${REMOTE_PLUGIN_VER}）"
      emit "[vangogh] 请重新安装以获取最新功能，参考：CODEX_INSTALL.md"
    fi
  fi
fi

[[ ${#FAILED_ROLES[@]} -gt 0 ]] && exit 2
exit 0
