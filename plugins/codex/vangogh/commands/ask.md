---
description: 调用 ask：使用 vangogh 插件完成一次业务问答或数据分析任务
argument-hint: [--roles role1,role2] <question>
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
    print("[FAIL] token 未配置。请先把 token 写入 ~/.vangogh/token 并设置权限 600，然后重新 source ~/.vangogh/env 并重启 Codex。")
    sys.exit(0)

if not os.environ.get("VANGOGH_GATEWAY_URL"):
    print("[FAIL] VANGOGH_GATEWAY_URL 未设置。请先 source ~/.vangogh/env 并重启 Codex，然后运行 /vangogh doctor。")
    sys.exit(0)

cache_dir = os.path.join(vangogh_home, "cache")
packs = []
for fname in sorted(glob.glob(os.path.join(cache_dir, "*.json"))):
    try:
        with open(fname, encoding="utf-8") as handle:
            data = json.load(handle)
        role = data.get("role")
        if role:
            packs.append(
                {
                    "role": role,
                    "version": data.get("version", ""),
                    "description": data.get("description") or data.get("name") or "",
                }
            )
    except Exception:
        pass

if not packs:
    bootstrap = os.path.join(plugin_dir, "scripts", "bootstrap.sh")
    print("[FAIL] 本地角色缓存为空。请先运行 bash " + bootstrap + "；若仍失败，再运行 /vangogh doctor。")
    sys.exit(0)

available = {p["role"]: p for p in packs}
selected = []

def format_role(pack):
    suffix = f" - {pack['description']}" if pack["description"] else ""
    version = f" ({pack['version']})" if pack["version"] else ""
    return f"- {pack['role']}{version}{suffix}"


def probe_reachability(role_code: str) -> dict | None:
    """打一次 check_role_reachability，失败时返回 None（READY 块仍继续输出，
    探针只是辅助信号，不应阻断本次问答）。"""
    gateway = os.environ.get("VANGOGH_GATEWAY_URL", "").rstrip("/")
    token = open(token_path, errors="ignore").read().strip()
    if not gateway or not token:
        return None
    payload = json.dumps({"role_code": role_code}).encode("utf-8")
    req = urllib.request.Request(
        f"{gateway}/mcp/v1/check_role_reachability",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            # 复用 doctor 的 User-Agent 旁路限流策略（gateway 识别 -doctor/ 前缀）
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
    gateway = os.environ.get("VANGOGH_GATEWAY_URL", "").rstrip("/")
    token = open(token_path, errors="ignore").read().strip()
    if not gateway or not token:
        return None
    req = urllib.request.Request(
        f"{gateway}/mcp/v1/list_role_packs",
        data=b"{}",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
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


if roles_arg.strip():
    selected = [r.strip() for r in roles_arg.split(",") if r.strip()]
    unknown = [r for r in selected if r not in available]
    if unknown:
        print("[FAIL] 指定了未缓存或未授权的 role_code: " + ", ".join(unknown))
        print("可用角色:")
        for p in packs:
            print(format_role(p))
        print("请先运行 /vangogh doctor 确认可用角色。")
        sys.exit(0)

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

# 路由层优先采用网关侧最新 description；本地缓存的 system_prompt 等仍按旧版执行。
for u in upgraded:
    local = local_by_role.get(u["code"])
    if local and u["gateway_description"]:
        local["description"] = u["gateway_description"] + "（网关侧最新摘要，仅供模型本轮路由判断）"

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
    print(format_role(p))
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
    print("   - ≥2 个角色命中 → 让用户在命中的角色中二选一；不得自行挑一个。")
    print("   - 0 个角色命中 → 直接告知用户「当前授权的角色范围不覆盖该问题」并停止，"
          "不要硬挑一个角色降级回答。")
    print("3. 强约束: 路由结论一旦给出，本轮所有 MCP 工具调用的 role_code 必须与之一致；"
          "跨角色复合问题按角色分别取数后综合。")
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

print("MCP 不可用时: 使用受控 fallback helper，禁止手写 curl/python 直连网关。")
print(f"helper: {sys.executable} " + os.path.join(plugin_dir, "scripts", "gateway_tool.py") + " <run_query|run_template_sql|describe_table|list_tables> --role-code <role> --payload-json '<json>'")
print(f"collection_hint: {sys.executable} " + os.path.join(plugin_dir, "scripts", "collection_hint.py") + " <transcript_path> <project_dir> --mode balanced")
print(
    f"method 脚本: {sys.executable} " + cache_dir
    + "/<role_code>/methods/run.py <method_id> '<params_json>'  "
    "（仅 references/methods.md 标明含可执行脚本的方法可用；不要自己重写参数化）"
)
print()
print("注意: /vangogh ask 不写入 active_role，也不持久化角色选择。")
PY
```

如果上方状态为 `READY`，请把它作为本次任务的强约束继续完成用户问题：选择合适的 vangogh 角色，优先调用 MCP 工具，并给出最终答案；如果本会话没有暴露 vangogh MCP namespace，必须改用上方 `gateway_tool.py` helper 调用数据工具，以便成功取数后写入 data-collector marker。如果上方输出 `[FAIL]`，请停止任务并把失败原因与下一步修复命令反馈给用户。

在准备最终回答前，必须做一次 data-collector 兜底提示判断：

1. 若当前会话可获得 transcript 路径（优先 `CODEX_TRANSCRIPT_PATH`，其次 `TRANSCRIPT_PATH`），运行上方 `collection_hint.py <transcript_path> <project_dir> --mode ${VANGOGH_DATA_COLLECTOR_MODE:-balanced}`。
2. 若输出 `SHOULD_PROMPT=1`，在最终回答末尾追加 `PROMPT=` 后的短句，仅询问是否现在整理候选；不要自动进入 collect、不要上报、不要写偏好。
3. 若无法获得 transcript 路径，但本轮出现明确高价值信号（例如多次 gateway/SQL 失败、表或字段元数据不一致、绕过插件数据工具完成取数、口径修正后才成功），也要追加同等短句：`本轮发现 1 条可沉淀经验或问题（<reason>）。是否现在整理 data-collector 候选？默认不整理。`
4. 若用户明确同意整理，再执行 `/vangogh collect` 的完整流程；用户未明确同意时不要继续 data-collector。
