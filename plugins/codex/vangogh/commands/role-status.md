---
description: 列出当前 token 已绑定的角色包，并对照本地缓存版本
---

```bash
!set +e
# Windows 编码兼容层（mac/linux no-op）。__VANGOGH_COMPAT_LOADED 是注入标记，勿删。
__VANGOGH_COMPAT_LOADED=1
__VANGOGH_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd 2>/dev/null || pwd)"
for _wc in "$__VANGOGH_DIR/_shared/windows_compat.sh" \
           "$__VANGOGH_DIR/../scripts/_shared/windows_compat.sh" \
           "$__VANGOGH_DIR/../../../_shared/windows_compat.sh" \
           "$__VANGOGH_DIR/../../../../plugins/_shared/windows_compat.sh"; do
  [ -r "$_wc" ] && . "$_wc" && break
done
if command -v vangogh_detect_python >/dev/null 2>&1; then
  PYBIN=$(vangogh_detect_python) || { printf '%s\n' "[FAIL] 未找到可用 Python 解释器" >&2; exit 1; }
  vangogh_python_env
else
  PYBIN="python3"
fi

TOKEN=$(cat ~/.vangogh/token 2>/dev/null)
VANGOGH_HOME="${VANGOGH_HOME:-$HOME/.vangogh}"
PLUGIN_DIR_GUESS="${CODEX_PLUGIN_ROOT:-${VANGOGH_PLUGIN_DIR:-$HOME/.vangogh/codex-plugin}}"

echo "=== 网关侧可用角色 ==="
if [ -z "$TOKEN" ]; then
  echo "未设置 token，请先运行 /vangogh token-set <token>"
elif [ -z "${VANGOGH_GATEWAY_URL:-}" ]; then
  echo "未设置 VANGOGH_GATEWAY_URL"
else
  curl -fsS -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -X POST "$VANGOGH_GATEWAY_URL/mcp/v1/list_role_packs" -d '{}' \
    | "$PYBIN" -m json.tool 2>/dev/null \
    || echo "list_role_packs 调用失败"
fi

echo
echo "=== 本地缓存角色 ==="
CACHED_LIST=$("$PYBIN" "$PLUGIN_DIR_GUESS/scripts/list_cached_roles.py" "$VANGOGH_HOME/cache" 2>/dev/null)
if [ -n "$CACHED_LIST" ]; then
  printf '%s\n' "$CACHED_LIST" | while IFS=$'\t' read -r role ver; do
    echo "- $role (v$ver)"
  done
else
  echo "(空) 运行 bash $PLUGIN_DIR_GUESS/scripts/bootstrap.sh 进行首次拉取"
fi
```
