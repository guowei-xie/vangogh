---
description: 显式使用 vangogh 插件完成一次问答或分析任务
argument-hint: [--roles role1,role2] <question>
allowed-tools: Bash
---

解析本次任务参数，校验本地角色缓存，并输出本次问答的角色约束。`--roles` 只对当前问题生效，不写入任何持久状态。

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
# 兜底：windows_compat 未加载时 PYBIN 退化为 python3；若它根本不可执行，明确报 [FAIL] 并早退，
# 否则下面的 heredoc 在 set +e 下会静默失败、让模型既看不到 READY 也看不到 FAIL。
if ! command -v "$PYBIN" >/dev/null 2>&1; then
  printf '%s\n' "[FAIL] Python 解释器不可用：$PYBIN。请确认环境内有 python3 后重试，或运行 /vangogh:doctor。"
  exit 0
fi

VANGOGH_HOME="${VANGOGH_HOME:-$HOME/.vangogh}"
PLUGIN_DIR_GUESS="${VANGOGH_PLUGIN_DIR:-$HOME/.vangogh/plugin}"

"$PYBIN" - "$VANGOGH_HOME" "$PLUGIN_DIR_GUESS" "$@" <<'PY'
import glob
import json
import os
import sys
import urllib.error
import urllib.request

vangogh_home = sys.argv[1]
plugin_dir = sys.argv[2]
argv = sys.argv[3:]

roles_arg = ""
question_parts = []
i = 0
while i < len(argv):
    arg = argv[i]
    if arg == "--roles":
        if i + 1 >= len(argv):
            print("[FAIL] --roles 缺少参数。用法：/vangogh ask [--roles role1,role2] <question>")
            sys.exit(0)
        roles_arg = argv[i + 1]
        i += 2
        continue
    if arg.startswith("--roles="):
        roles_arg = arg.split("=", 1)[1]
        i += 1
        continue
    question_parts.append(arg)
    i += 1

question = " ".join(question_parts).strip()
if not question:
    print("[FAIL] 缺少问题。用法：/vangogh ask [--roles role1,role2] <question>")
    sys.exit(0)

token_path = os.path.join(vangogh_home, "token")
if not os.path.isfile(token_path) or not open(token_path, errors="ignore").read().strip():
    print("[FAIL] token 未配置。请先运行 /vangogh token-set <token>，然后重启 Claude Code 会话。")
    sys.exit(0)

TOKEN = open(token_path, errors="ignore").read().strip()


def _parse_env_gateway_url(env_path: str) -> str:
    """从 ~/.vangogh/env 抠出 VANGOGH_GATEWAY_URL 字面值（与 render_mcp_config 同口径）。
    只认简单字面量；含命令替换 $(...) / ${...} 的行跳过。"""
    try:
        with open(env_path, encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except OSError:
        return ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if not line.startswith("VANGOGH_GATEWAY_URL="):
            continue
        value = line[len("VANGOGH_GATEWAY_URL="):].strip()
        if value and value[0] in ("'", '"') and value[-1] == value[0]:
            value = value[1:-1]
        if "$(" in value or "${" in value:
            continue
        return value
    return ""


# 网关地址：进程环境 > ~/.vangogh/env 文件。
# 烘焙模式下 MCP 走已注册工具，但本命令子壳的环境变量可能为空——必须兜到 env 文件，
# 否则会把「能用」误报成「未设置」。两者皆空才是真未配置。
GATEWAY_URL = (
    os.environ.get("VANGOGH_GATEWAY_URL")
    or _parse_env_gateway_url(os.path.join(vangogh_home, "env"))
    or ""
).rstrip("/")
if not GATEWAY_URL:
    print("[FAIL] 未找到 VANGOGH_GATEWAY_URL（进程环境与 ~/.vangogh/env 均无）。"
          "请运行 /vangogh token-set <token> 重新烘焙配置，或 source ~/.vangogh/env 后重启会话，再运行 /vangogh doctor。")
    sys.exit(0)


def probe_mcp_ready() -> tuple[bool, str]:
    """硬探活：POST {gateway}/mcp/v1 走 JSON-RPC initialize 握手，确认 Claude Code 能注册
    vangogh MCP server（即模型本会话真的拿得到 run_query 等工具）。返回 (ok, detail)。"""
    payload = json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2024-11-05", "capabilities": {}},
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{GATEWAY_URL}/mcp/v1",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {TOKEN}",
            "User-Agent": "vangogh-ask-probe/0.1",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        result = (body.get("result") or {}) if isinstance(body, dict) else {}
        if "protocolVersion" in result:
            return True, str(result.get("protocolVersion") or "?")
        return False, "网关未返回 protocolVersion（疑似只有 REST、无 MCP transport）"
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}"
    except Exception as e:
        return False, type(e).__name__


_mcp_ok, _mcp_detail = probe_mcp_ready()
if not _mcp_ok:
    print("[FAIL] vangogh MCP 未就绪（" + _mcp_detail + "）。")
    print("       Claude Code 没注册 vangogh MCP server，本会话拿不到 run_query 等取数工具。")
    print("       修复：SessionStart 已把网关地址 + token 烘焙进 .mcp.json —— 请【完全退出并重启 claude】即可生效；")
    print("             若仍失败，运行 /vangogh:doctor --fix 做诊断与重烘焙。")
    print("       严禁绕过：不要用 curl / urllib 直接打网关 /mcp/v1/* 取数，也不要盲探工具是否存在；停止并把上述修复步骤反馈给用户。")
    sys.exit(0)

cache_dir = os.path.join(vangogh_home, "cache")
packs = []
for fname in sorted(glob.glob(os.path.join(cache_dir, "*.json"))):
    try:
        with open(fname, encoding="utf-8") as f:
            data = json.load(f)
        role = data.get("role")
        if role:
            packs.append({
                "role": role,
                "version": data.get("version", ""),
                "description": data.get("description") or data.get("name") or "",
            })
    except Exception:
        pass

if not packs:
    print("[FAIL] 本地角色缓存为空。请先运行 bash ~/.vangogh/plugin/scripts/bootstrap.sh；若仍失败，再运行 /vangogh doctor。")
    sys.exit(0)

available = {p["role"]: p for p in packs}
selected = []
if roles_arg.strip():
    selected = [r.strip() for r in roles_arg.split(",") if r.strip()]
    unknown = [r for r in selected if r not in available]
    if unknown:
        print("[FAIL] 指定了未缓存或未授权的 role_code: " + ", ".join(unknown))
        print("可用角色:")
        for p in packs:
            suffix = f" - {p['description']}" if p["description"] else ""
            print(f"- {p['role']} (v{p['version']}){suffix}")
        print("请先运行 /vangogh role status 确认可用角色。")
        sys.exit(0)

def probe_reachability(role_code: str) -> dict | None:
    """打一次 check_role_reachability，失败时返回 None（READY 块仍继续输出，
    探针只是辅助信号，不应阻断本次问答）。"""
    if not GATEWAY_URL or not TOKEN:
        return None
    payload = json.dumps({"role_code": role_code}).encode("utf-8")
    req = urllib.request.Request(
        f"{GATEWAY_URL}/mcp/v1/check_role_reachability",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {TOKEN}",
            # vangogh-ask-probe/ 前缀已在网关 rate_limit 旁路名单内，探多角色/多表不会自限流
            "User-Agent": "vangogh-ask-probe/0.1",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8"))
        except Exception:
            return None
    except Exception:
        return None


def probe_role_packs() -> list[dict] | None:
    """打一次 list_role_packs，返回网关侧当前可用角色清单
    [{code, name, description, current_version}, …]，失败时返回 None（软告警，不阻断）。
    用于在本轮 ask 内感知会话开始后才发生的「权限新增 / 撤销 / 版本升级」三类变化。"""
    if not GATEWAY_URL or not TOKEN:
        return None
    req = urllib.request.Request(
        f"{GATEWAY_URL}/mcp/v1/list_role_packs",
        data=b"{}",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {TOKEN}",
            "User-Agent": "vangogh-ask-probe/0.1",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode("utf-8"))
        except Exception:
            return None
        if isinstance(body, dict) and "error" in body:
            return None
    except Exception:
        return None
    if not isinstance(body, list):
        return None
    return body


# --- 角色变化探针：会话开始到本次 ask 之间发生的三类变化（新增 / 撤销 / 升版）---
# 网关侧最新角色列表 -> 与本地缓存 diff -> 写入 READY 块；探针失败软告警不阻断。
gateway_packs = probe_role_packs()
local_by_role = {p["role"]: p for p in packs}
gateway_by_role: dict[str, dict] = {}
granted_codes: list[str] = []
revoked_codes: list[str] = []
upgraded: list[dict] = []
role_changes_note: str | None = None
if gateway_packs is None:
    role_changes_note = "角色变化探针失败，本轮按本地缓存继续"
else:
    gateway_by_role = {item.get("code", ""): item for item in gateway_packs if item.get("code")}
    granted_codes = sorted(set(gateway_by_role) - set(local_by_role))
    revoked_codes = sorted(set(local_by_role) - set(gateway_by_role))
    for code, item in sorted(gateway_by_role.items()):
        local = local_by_role.get(code)
        if not local:
            continue
        gw_ver = item.get("current_version") or ""
        lo_ver = local.get("version") or ""
        if gw_ver and lo_ver and gw_ver != lo_ver:
            upgraded.append({
                "code": code,
                "gateway_version": gw_ver,
                "local_version": lo_ver,
                "gateway_description": item.get("description") or "",
            })

if revoked_codes:
    packs = [p for p in packs if p["role"] not in set(revoked_codes)]
    for code in revoked_codes:
        available.pop(code, None)
        local_by_role.pop(code, None)

if selected:
    bad_selected = [r for r in selected if r in set(revoked_codes)]
    if bad_selected:
        print("[FAIL] --roles 指定的角色已被网关撤销/停用: " + ", ".join(bad_selected))
        print("请运行 /vangogh role-status 查看当前可用角色，或更换 --roles 参数后重试。")
        sys.exit(0)

print("=== vangogh ask ===")
print("状态: READY")
print("问题:")
print(question)
print()
print("--- 角色变化探针（本轮探针，仅供模型参考）---")
if role_changes_note:
    print(role_changes_note)
elif not (granted_codes or revoked_codes or upgraded):
    print("本地缓存与网关一致，无新增/撤销/升版。")
else:
    if granted_codes:
        print(
            "新授权角色 " + ", ".join(granted_codes) +
            " 未在本地缓存，请运行 /vangogh role-status 查看，或重启会话让 SessionStart 自动拉取 manifest。"
            "本轮路由仍按当前缓存范围。"
        )
    if revoked_codes:
        print(
            "角色 " + ", ".join(revoked_codes) +
            " 已被网关撤销/停用，本轮自动从可用列表剔除。"
        )
    for u in upgraded:
        line = (
            f"{u['code']}: 网关已发布新版本 {u['gateway_version']}，本地缓存仍为 {u['local_version']}；"
            "本轮路由仍按本地缓存的 description/system_prompt 执行。"
            "运行 /vangogh role-status 或重启会话以拉新 manifest。"
        )
        if u["gateway_description"]:
            line += f" 网关侧最新摘要: {u['gateway_description']}"
        print(line)
print()

print("可用角色:")
for p in packs:
    desc = p["description"]
    upgrade_match = next((u for u in upgraded if u["code"] == p["role"]), None)
    if upgrade_match and upgrade_match["gateway_description"]:
        # 路由层优先采用网关侧最新 description；本地缓存的 system_prompt 等仍按旧版执行。
        desc = upgrade_match["gateway_description"] + "（网关侧最新摘要，仅供模型本轮路由判断）"
    suffix = f" - {desc}" if desc else ""
    print(f"- {p['role']} (v{p['version']}){suffix}")
print()

# 数据源 runtime status：在 READY 块里把每个在用角色的 ACL 表可达性透出，
# 避免模型一开局就基于不可达的表猜 SQL；不可达只是信号，不阻断流程。
scope_roles = selected if selected else [p["role"] for p in packs]
print("--- 数据源 runtime status（本轮探针，仅供模型参考）---")
has_any_unreachable = False
for role_code in scope_roles:
    snap = probe_reachability(role_code)
    if not snap or "error" in snap:
        err = (snap or {}).get("error", {}) if snap else {}
        err_code = err.get("code", "?")
        print(f"- {role_code}: 探针失败（{err_code}）；继续，但数据源边界未知")
        continue
    ok = snap.get("tables_ok") or []
    bad = snap.get("tables_unreachable") or []
    print(f"- {role_code}: OK={len(ok)} / 不可达={len(bad)} @ {snap.get('checked_at','?')}")
    for entry in bad:
        has_any_unreachable = True
        line = f"    ✗ {entry.get('table')}  [{entry.get('code','?')}]"
        if entry.get("hint"):
            line += f"  hint={entry['hint']}"
        print(line)

if has_any_unreachable:
    print(
        "执行约束: 上述 ✗ 表本轮不可达；如果用户问题依赖这些表，"
        "先告知数据源故障再决定是否继续，不要硬写 SQL 试图绕过。"
    )
print()

if selected:
    print("本次角色范围: " + ", ".join(selected))
    print("执行要求: 只能在上述 role_code 范围内调用 vangogh MCP 工具；多角色任务按角色分别取数后综合回答。")
else:
    print("本次角色范围: 自动选择")
    print("路由协议（在调用任何 MCP 工具前必须先完成）:")
    print("1. 匹配: 对上述每个可用角色，依据其 name+description 判断"
          "「是否覆盖本问题」并给一句理由。description 为空时按 name 字面意义判断，"
          "并标注「description 缺失，信号弱」。优先采纳标注「网关侧最新摘要」的 description。")
    print("2. 决策:")
    print("   - 仅 1 个角色命中 → 输出 `chosen role: <code>` + 一句理由，再继续后续 MCP 调用。")
    print("   - ≥2 个角色命中 → 调用 AskUserQuestion 让用户在命中的角色中二选一；不得自行挑一个。")
    print("   - 0 个角色命中 → 直接告知用户「当前授权的角色范围不覆盖该问题」并停止，"
          "不要硬挑一个角色降级回答。")
    print("3. 强约束: 路由结论一旦给出，本轮所有 MCP 工具调用的 role_code 必须与之一致；"
          "跨角色复合问题按角色分别取数后综合。")
print()
print("注意: /vangogh ask 不写入 active_role，也不持久化角色选择。")
PY
```

如果上方状态为 `READY`，请把它作为本次任务的强约束继续完成用户问题：选择合适的 vangogh 角色，按需调用 MCP 工具，并给出最终答案。如果上方输出 `[FAIL]`，请停止任务并把失败原因与下一步修复命令反馈给用户。

**取数硬约束**：所有取数只能走已注册的 vangogh MCP 工具（`mcp__…vangogh__*`，如 run_query / run_template_sql / describe_table / check_role_reachability）。**禁止**用 curl / urllib 等直接向网关 `/mcp/v1/*` 发 HTTP 请求来取数或绕过缺失的工具，**禁止**为「探测工具是否存在 / 探测入参」而盲发请求。若 MCP 工具不可用（含上方 `[FAIL] vangogh MCP 未就绪`），按提示停止并反馈修复步骤，不要自行降级为直连网关。
