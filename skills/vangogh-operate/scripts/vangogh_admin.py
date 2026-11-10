"""vangogh admin API 薄封装。

读 ../config.yaml 拿 base_url + Bearer 令牌（后台个人访问令牌 PAT）；对所有写动作打印将执行的
method + path + payload 摘要，便于 skill 给用户回放。请勿在生产环境无人值守运行。

令牌来源优先级：config.yaml 的 admin.token > ~/.vangogh/admin-token 文件。
兼容期：仍检出旧的 admin.username/password 时打 WARN 后继续（一个版本后移除）。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import httpx
import yaml

# 兼容 `python -m scripts.vangogh_admin` 与直接 `python scripts/vangogh_admin.py` 两种入口。
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from audit import (  # noqa: E402
    ASSET_KINDS,
    ATFILE_RE,
    GOVERNANCE_SEVERITIES,
    RequestFailedError,
    audit_platform_unowned,
    audit_role_governance,
    load_governance_checklist,
    memo_get,
    path_from_arg,
    summarize_findings,
)

SKILL_DIR = _SCRIPTS_DIR.parent
CONFIG_PATH = SKILL_DIR / "config.yaml"
ALT_CONFIG_PATH = SKILL_DIR / "config.yml"

LIST_PATH = {
    "metric": "/metrics",
    "method": "/methods",
    "sql_template": "/sql-templates",
    "system_prompt": "/system-prompts",
    "workflow": "/workflows",
    "table_doc": "/tables",
}
# target_kind 全集（与后端 change_proposal_svc.TARGET_KINDS 对齐），用于校验 CLI 入参。
PROPOSAL_TARGET_KINDS = (
    *ASSET_KINDS,
    "role_pack_version",
    "role_pack_meta",
    "system_agent",
)


def _load_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        if ALT_CONFIG_PATH.exists():
            sys.stderr.write(
                f"[vangogh_admin] 配置文件名错误：检测到 {ALT_CONFIG_PATH}\n"
                f"  本脚本只读取 {CONFIG_PATH}，请重命名为 config.yaml 并 chmod 600。\n"
            )
            sys.exit(2)
        sys.stderr.write(
            f"[vangogh_admin] 配置缺失：{CONFIG_PATH}\n"
            f"  请复制 {SKILL_DIR / 'assets' / 'config.example.yaml'} 到上述路径并填写。\n"
        )
        sys.exit(2)
    cfg = yaml.safe_load(CONFIG_PATH.read_text("utf-8")) or {}
    admin = cfg.get("admin") or {}
    if not admin.get("base_url"):
        sys.stderr.write("[vangogh_admin] config.yaml admin.base_url 未填写\n")
        sys.exit(2)
    return cfg


def _load_admin_token(cfg: dict[str, Any]) -> str:
    """取后台个人访问令牌（PAT）。优先 config.yaml admin.token，其次 ~/.vangogh/admin-token。"""
    admin = cfg.get("admin") or {}
    token = (admin.get("token") or "").strip()
    if token:
        return token
    vangogh_home = Path(os.environ.get("VANGOGH_HOME") or (Path.home() / ".vangogh"))
    token_path = vangogh_home / "admin-token"
    try:
        token = token_path.read_text(encoding="utf-8").strip()
    except OSError:
        token = ""
    if token:
        return token
    # 兼容期兜底：旧配置里若还留着 username/password，提示迁移；不再支持 Basic Auth。
    if admin.get("username") or admin.get("password"):
        sys.stderr.write(
            "[vangogh_admin] 检测到已废弃的 admin.username/password：后台已改令牌鉴权。\n"
            "  请在运营后台『后台用户』→ 打开你的账号 → 『签发令牌』签发 PAT，填到 config.yaml 的 admin.token，\n"
            "  或写入 ~/.vangogh/admin-token。\n"
        )
    else:
        sys.stderr.write(
            "[vangogh_admin] 未找到后台令牌：请填 config.yaml 的 admin.token 或 ~/.vangogh/admin-token\n"
        )
    sys.exit(2)


def _client(cfg: dict[str, Any]) -> httpx.Client:
    admin = cfg["admin"]
    token = _load_admin_token(cfg)
    return httpx.Client(
        base_url=admin["base_url"].rstrip("/") + "/admin/api/v1",
        headers={"Authorization": f"Bearer {token}"},
        timeout=30.0,
    )


def _api_prefix_path(path: str) -> str:
    return "/admin/api/v1" + path


def _candidate_openapi_paths(path: str) -> list[str]:
    prefixed = _api_prefix_path(path)
    templated = re.sub(r"/\d+(?=/|$)", "/{id}", prefixed)
    if templated == prefixed:
        return [prefixed]
    return [prefixed, templated]


def _load_live_openapi_paths(client: httpx.Client) -> dict[str, Any] | None:
    try:
        openapi_url = client.base_url.copy_with(path="/openapi.json", query=None, fragment=None)
        resp = client.get(openapi_url)
        if resp.status_code >= 400:
            return None
        if "json" not in resp.headers.get("content-type", ""):
            return None
        data = resp.json()
    except Exception:
        return None
    paths = data.get("paths")
    return paths if isinstance(paths, dict) else None


def _route_supports(client: httpx.Client, method: str, path: str) -> bool | None:
    paths = _load_live_openapi_paths(client)
    if paths is None:
        return None
    route_methods = [
        methods for candidate in _candidate_openapi_paths(path)
        if isinstance((methods := paths.get(candidate)), dict)
    ]
    if not route_methods:
        return False
    return any(method.lower() in methods for methods in route_methods)


def _assert_route_supported(client: httpx.Client, method: str, path: str) -> None:
    supported = _route_supports(client, method, path)
    if supported is not False:
        return
    sys.stderr.write(
        f"[vangogh_admin] 运行中的后台未暴露 {method} {_api_prefix_path(path)}\n"
        "  本地 vangogh 源码可能已经包含该接口，但当前服务进程尚未重启到最新代码。\n"
        "  请重启 vangogh-admin 后再重试；不要用直建 proposal 代替素材消费，否则 source_material_id 与 consumed 状态会丢失。\n"
    )
    sys.exit(4)


def _confirm_prod(cfg: dict[str, Any]) -> None:
    if (cfg.get("environment") or "").lower() == "prod":
        sys.stderr.write("[vangogh_admin] environment=prod，写动作前请输入 'I AM SURE' 确认: ")
        sys.stderr.flush()
        if sys.stdin.readline().strip() != "I AM SURE":
            sys.exit(3)


def _request(client: httpx.Client, method: str, path: str, **kwargs) -> Any:
    resp = client.request(method, path, **kwargs)
    if resp.status_code >= 400:
        try:
            body = resp.json()
        except Exception:
            body = {"text": resp.text}
        if resp.status_code == 405:
            supported = _route_supports(client, method, path)
            if supported is False:
                body["diagnosis"] = (
                    "运行中的后台 OpenAPI 未暴露该 method/path；优先重启或升级 vangogh-admin，"
                    "不要盲目改用直建 proposal 污染素材池链路。"
                )
        sys.stderr.write(f"[vangogh_admin] {method} {path} -> {resp.status_code}\n{json.dumps(body, ensure_ascii=False, indent=2)}\n")
        raise RequestFailedError(resp.status_code)
    if resp.headers.get("content-type", "").startswith("application/json"):
        return resp.json()
    return resp.text


def _print(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _default_actor(cfg: dict[str, Any]) -> str:
    return cfg.get("defaults", {}).get("reviewer_label") or os.environ.get("USER", "unknown")


# --------------- whoami ---------------

def cmd_whoami(args, cfg, client):
    """确认当前令牌身份与角色域：GET /session。

    bound_role_pack 非空 = 绑定角色运营，写动作受角色域收敛（跨角色目标可参与提案、
    但 apply/reject 与资产直写会被 403 SCOPE_DENIED 拦）；null = 全量视角（超管/未绑定）。
    """
    resp = _request(client, "GET", "/session")
    perms = resp.get("permissions") or []
    _print({
        "username": resp.get("username"),
        "display_name": resp.get("display_name"),
        "is_super": resp.get("is_super"),
        "bound_role_pack": resp.get("bound_role_pack"),
        "scope": (
            "全量视角（写动作不受角色域限制）"
            if resp.get("is_super") or not resp.get("bound_role_pack")
            else "绑定角色域（写动作影响对象限本角色包，跨角色需移交全量运营）"
        ),
        "permissions_count": len(perms),
        "permissions": perms,
    })


# --------------- inventory ---------------

def _summarize_role_packs(rps: list[dict[str, Any]]) -> dict[str, Any]:
    """角色包全景。

    **不要**在这里数 ``status == "released"``。"released" 只是 RolePackVersion.status
    的取值；RolePack.status 的 DB 枚举是 draft/active/archived（common/models.py），
    MySQL 层面存不进 "released"，所以那个计数恒为 0——一个看起来像数据的常量假值。
    （这个坑的来源是本 skill 自己的 references/data-model.md 把枚举写错了，代码照抄。）

    这里用 ``current_version`` 非空作为"客户端当前真能用"的判据。它与
    ``status == "active"`` 由 release / unrelease / archive 三处事务同时写
    （admin/services/role_pack_svc.py），正常数据下必然同值；不同值说明库被手工改过，
    单独放进 status_current_version_mismatch 报出来。

    注意 ``GET /role-packs`` 默认已过滤 archived（admin/routes/role_packs.py），
    所以 total 的语义是"未归档的包数"，字段名如实写成 total_unarchived。
    """
    draft_only = [r for r in rps if not r.get("current_version")]
    mismatch = [
        r.get("code")
        for r in rps
        if bool(r.get("current_version")) != (r.get("status") == "active")
    ]
    out: dict[str, Any] = {
        "total_unarchived": len(rps),
        "with_released_version": len(rps) - len(draft_only),
        "draft_only": len(draft_only),
        "draft_only_codes": sorted(r.get("code") or "?" for r in draft_only),
        # 列表接口白送的字段，零额外请求，且正好回答"哪些发布版落后于资产"
        "current_version_stale_ref_gt0": sum(
            1 for r in rps if (r.get("current_version_stale_ref_count") or 0) > 0
        ),
        "note": "archived 角色包不在此视图内（列表接口默认过滤）",
    }
    if mismatch:
        out["status_current_version_mismatch"] = sorted(c for c in mismatch if c)
    return out



def cmd_inventory_overview(args, cfg, client):
    out: dict[str, Any] = {"assets": {}}
    for k, p in LIST_PATH.items():
        rows = _request(client, "GET", p)
        if k == "table_doc":
            out["assets"][k] = {"total": len(rows)}
        else:
            stale = sum(1 for r in rows if r.get("stale_ref_count", 0) > 0)
            disabled = sum(1 for r in rows if not r.get("enabled", True))
            out["assets"][k] = {"total": len(rows), "disabled": disabled, "stale_ref_gt0": stale}
    rps = _request(client, "GET", "/role-packs")
    out["role_packs"] = _summarize_role_packs(rps)
    fbs = _request(client, "GET", "/feedback", params={"status": "new"})
    out["feedback_new"] = len(fbs)
    props = _request(client, "GET", "/change-proposals", params={"status": "proposed"})
    out["proposals_proposed"] = len(props)
    sas = _request(client, "GET", "/system-agents")
    out["system_agents_active"] = [s for s in sas if s.get("status") == "active"]
    out["system_agents_draft"] = [
        {"id": s["id"], "name": s["name"], "version": s["version"], "updated_at": s.get("updated_at")}
        for s in sas if s.get("status") == "draft"
    ]
    # 提案池里和 system_agent 相关的活跃提案，方便一眼看到"未审"的全局 agent 改动
    sa_props = _request(
        client, "GET", "/change-proposals",
        params={"target_kind": "system_agent", "status": "proposed"},
    )
    out["system_agents_proposed"] = [
        {"id": p["id"], "target_code": p["target_code"], "kind": p["kind"], "summary": p.get("summary")}
        for p in sa_props
    ]
    _print(out)


def cmd_inventory_system_agents(args, cfg, client):
    """列全局 agent；默认列 active，可用 --status all/draft/archived 切换。"""
    rows = _request(client, "GET", "/system-agents", params=({"name": args.name} if args.name else None))
    if args.status and args.status != "all":
        rows = [r for r in rows if r.get("status") == args.status]
    # 同名分组，给出当前 active 与历史版本数
    grouped: dict[str, dict[str, Any]] = {}
    for r in rows:
        bucket = grouped.setdefault(
            r["name"],
            {"name": r["name"], "active": None, "drafts": [], "archived_count": 0},
        )
        slim = {"id": r["id"], "version": r["version"], "updated_at": r.get("updated_at")}
        if r["status"] == "active":
            bucket["active"] = slim
        elif r["status"] == "draft":
            bucket["drafts"].append(slim)
        else:
            bucket["archived_count"] += 1
    _print(list(grouped.values()) if args.group else rows)


def cmd_inventory_system_agent_detail(args, cfg, client):
    _print(_request(client, "GET", f"/system-agents/{args.id}"))


def cmd_inventory_list(args, cfg, client):
    kind = args.kind
    if kind not in LIST_PATH:
        sys.stderr.write(f"未知 kind: {kind}；候选: {ASSET_KINDS}\n")
        sys.exit(2)
    rows = _request(client, "GET", LIST_PATH[kind])
    if args.stale:
        rows = [r for r in rows if r.get("stale_ref_count", 0) > 0]
    if args.search:
        kw = args.search.lower()
        rows = [r for r in rows if kw in (r.get("code") or r.get("name") or "").lower()
                or kw in (r.get("name") or "").lower()]
    _print(rows)


def cmd_inventory_detail(args, cfg, client):
    kind = args.kind
    if kind == "table_doc":
        _print(_request(client, "GET", f"/tables/{args.code}"))
        return
    rows = _request(client, "GET", LIST_PATH[kind])
    row = next((r for r in rows if r.get("code") == args.code), None)
    if row is None:
        sys.stderr.write(f"未找到 {kind} code={args.code}\n")
        sys.exit(1)
    _print(_request(client, "GET", f"{LIST_PATH[kind]}/{row['id']}"))


def cmd_inventory_role_pack(args, cfg, client):
    _print(_request(client, "GET", f"/role-packs/{args.code}"))


def cmd_inventory_manifest(args, cfg, client):
    _print(_request(client, "GET", f"/role-packs/{args.code}/versions/{args.version}/manifest"))


def cmd_inventory_introspect(args, cfg, client):
    """业务库只读 schema 探查；不写 tables_meta。

    返回 ``columns_json`` 兼容形态，可直接粘到 ``target_kind=table_doc`` 提案的 payload。
    """
    resp = _request(client, "GET", f"/_introspect/duckdb/tables/{args.table}")
    if args.columns_only:
        _print(resp.get("columns", []))
    else:
        _print(resp)


def cmd_inventory_list_tables(args, cfg, client):
    """枚举业务库 allowed_schemas 内的全部表（只读，不查 tables_meta）。

    用途：批量起 table_doc 提案前先看面，确认哪些表已落在 ``allowed_schemas`` 里。
    与 ``inventory list table_doc`` 的差别——后者只看已沉淀到平台的元数据，本命令看
    底层 DuckDB 真实存在的表名。
    """
    rows = _request(client, "GET", "/_introspect/duckdb/tables")
    if args.schema:
        rows = [r for r in rows if r.get("schema") == args.schema]
    if args.names_only:
        _print([r.get("name") for r in rows])
    else:
        _print(rows)


def cmd_inventory_query(args, cfg, client):
    """对业务库跑只读 SQL（需后台账号持有 ``duckdb.query`` 权限）。

    服务端每次调用都落审计日志；本命令仅适合提案验证 / 小样探查，不要作为生产取数。
    ``--sql`` 接 SQL 文本或 ``@file.sql`` 路径；``--csv`` 输出表头 + 行到 stdout。
    """
    sql_arg = args.sql
    if sql_arg.startswith("@"):
        sql = Path(sql_arg[1:]).read_text("utf-8")
    else:
        sql = sql_arg
    body: dict[str, Any] = {"sql": sql}
    if args.limit is not None:
        body["limit"] = args.limit
    resp = _request(client, "POST", "/_introspect/duckdb/query", json=body)
    if args.csv:
        writer = csv.writer(sys.stdout)
        writer.writerow(resp.get("columns", []))
        for r in resp.get("rows", []):
            writer.writerow(r)
        if resp.get("truncated"):
            sys.stderr.write(
                f"[vangogh_admin] 结果截断在 {resp.get('row_count')} 行 "
                f"(limit={resp.get('limit')})，加 --limit 或缩 WHERE 继续。\n"
            )
    else:
        _print(resp)


# --------------- inventory audit ---------------

def _make_request_get(client: httpx.Client):
    """把 _request 包成只读 GET 适配器，传给 audit.* 函数；audit 模块不感知 httpx 细节。"""
    def _get(path: str, **kwargs: Any) -> Any:
        return _request(client, "GET", path, **kwargs)
    return _get


def _print_checklist_rationale(entry: dict[str, Any]) -> None:
    """治理清单条目附带的判断依据与处置，scenario-governance.md 要求原样转述给运营。"""
    if entry.get("why"):
        print("  why: " + entry["why"])
    if entry.get("remedy"):
        print("  remedy: " + entry["remedy"])
    for ex in entry.get("exemptions") or []:
        print(f"  豁免: {ex}")


def _emit_findings(findings: list[dict[str, Any]]) -> None:
    summary = summarize_findings(findings)
    # 人类可读：先打 summary，再按 severity error→warn→info 排序逐条概述
    print(json.dumps({"summary": summary}, ensure_ascii=False, indent=2))
    order = {"error": 0, "warn": 1, "info": 2}
    # 同一清单条目常命中几十条，依据与处置只在首条打一次，免得淹掉各条不同的 evidence
    explained: set[str] = set()
    for f in sorted(findings, key=lambda x: (order.get(x["severity"], 9), x["category"], x["code"])):
        print()
        print(f"[{f['severity'].upper()}] {f['category']}: {f['kind']}/{f['code']}  (id={f['finding_id']})")
        for ev in f["evidence"]:
            print("  evidence: " + json.dumps(ev, ensure_ascii=False, default=str))
        if f["affected_role_packs"]:
            print("  affected_role_packs: " + ", ".join(f["affected_role_packs"]))
        sug = f["suggestion"]
        if sug.get("action"):
            print(f"  action: {sug['action']}" + (" (cleanup_breaks_asset)" if sug.get("cleanup_breaks_asset") else ""))
        if sug.get("next_command"):
            print("  next: " + sug["next_command"])
        item = sug.get("checklist_item")
        if item in explained:
            print(f"  why / remedy：同 {item} 首条")
        else:
            _print_checklist_rationale(sug)
            if item:
                explained.add(item)


def cmd_inventory_audit_role(args, cfg, client):
    """按 governance_checklist.yaml 体检角色包；--all 出横向体量排序表 + 平台级（不归属任何角色）发现。"""
    if bool(args.code) == bool(args.all):
        sys.stderr.write("audit-role 需要指定一个角色包 code，或使用 --all（二选一）\n")
        sys.exit(2)
    try:
        checklist = load_governance_checklist(_path_from_arg(args.checklist))
    except ValueError as exc:
        sys.stderr.write(f"治理清单无效：{exc}\n")
        sys.exit(2)
    cache: dict[str, Any] = {}
    request_get = memo_get(_make_request_get(client), cache)
    if args.code:
        result = audit_role_governance(request_get, args.code, checklist=checklist)
        if args.json:
            _print({"summary": summarize_findings(result["findings"]), **result})
            return
        print(json.dumps({"metrics": result["metrics"]}, ensure_ascii=False, indent=2))
        _emit_findings(result["findings"])
        print("\n== 人工核对项（manual_checklist）==")
        for m in result["manual_checklist"]:
            print(f"[{m['severity'].upper()}] {m['id']} {m['title']}\n  核对: {m['hint']}")
            _print_checklist_rationale(m)
        return
    rows, skipped = [], []
    owned: set[str] = set()
    audited: list[str] = []
    for rp in request_get("/role-packs") or []:
        code = rp.get("code")
        if not code:
            continue
        try:
            result = audit_role_governance(request_get, code, checklist=checklist, cache=cache)
        except ValueError as exc:  # 无版本的草稿角色包
            skipped.append((code, str(exc)))
            continue
        except RequestFailedError as exc:  # 单个角色取数失败（404/403 等）不中断整批
            skipped.append((code, f"取数失败 HTTP {exc.status_code}"))
            continue
        owned.update(result["scope"])
        audited.append(code)
        sev = summarize_findings(result["findings"])["by_severity"]
        rows.append({**result["metrics"], **{k: sev.get(k, 0) for k in GOVERNANCE_SEVERITIES}})
    rows.sort(key=lambda r: (-r["error"], -r["warn"], -r["prompt_chars"]))
    platform = audit_platform_unowned(request_get, checklist, cache, owned, audited)
    if args.json:
        _print({
            "rows": rows,
            "skipped": [{"role_code": c, "reason": r} for c, r in skipped],
            "platform": {"summary": summarize_findings(platform), "findings": platform},
        })
        return
    print(f"{'role_code':28} {'prompt':>7} {'refs':>5} {'metric':>6} {'method':>6} {'sql':>4} {'wf':>3} {'tables':>6}  E/W/I")
    for r in rows:
        b = r["bound"]
        print(
            f"{r['role_code']:28} {r['prompt_chars']:>7} {r['prompt_refs']:>5} {b['metric']:>6} {b['method']:>6}"
            f" {b['sql_template']:>4} {b['workflow']:>3} {r['tables']:>6}  {r['error']}/{r['warn']}/{r['info']}"
        )
    for code, reason in skipped:
        print(f"{code:28} 跳过：{reason}")
    print("\n== 平台级（不归属任何角色：孤儿、未绑定资产间的重复等）==")
    _emit_findings(platform)

# --------------- feedback ---------------

def cmd_feedback_list(args, cfg, client):
    statuses = _split_csv(args.status)
    if statuses:
        # 后端单值；多值则分别拉合并
        results: list[dict] = []
        for s in statuses:
            results.extend(_request(client, "GET", "/feedback", params={"status": s}))
        _print(results)
    else:
        _print(_request(client, "GET", "/feedback"))


def cmd_feedback_get(args, cfg, client):
    _print(_request(client, "GET", f"/feedback/{args.id}"))


def cmd_feedback_unfinished_proposals(args, cfg, client):
    """列出所有还没有 agent/human revision 的 source_feedback proposal。"""
    out = []
    for status in ("draft", "proposed"):
        props = _request(client, "GET", "/change-proposals", params={"status": status})
        for p in props:
            if not p.get("source_feedback"):
                continue
            detail = _request(client, "GET", f"/change-proposals/{p['id']}")
            non_candidate = [r for r in detail["revisions"] if r["source"] != "candidate"]
            if not non_candidate:
                out.append({
                    "proposal_id": p["id"],
                    "source_feedback": p["source_feedback"],
                    "target_kind": p["target_kind"],
                    "target_code": p["target_code"],
                    "summary": p["summary"],
                    "status": p["status"],
                })
    _print(out)


# --------------- feedback materials ---------------

def cmd_material_list(args, cfg, client):
    params = {}
    if args.status:
        params["status"] = args.status
    if args.target_kind:
        params["target_kind"] = args.target_kind
    if args.limit:
        params["limit"] = args.limit
    _print(_request(client, "GET", "/feedback-materials", params=params))


def cmd_material_get(args, cfg, client):
    _print(_request(client, "GET", f"/feedback-materials/{args.id}"))


def cmd_material_propose(args, cfg, client):
    _confirm_prod(cfg)
    _assert_route_supported(client, "POST", f"/feedback-materials/{args.id}/propose")
    body = {
        "target_kind": args.target_kind,
        "target_code": args.target_code,
        "kind": args.kind,
        "payload": _payload_from_arg(args.payload),
        "author": args.author or _default_actor(cfg),
        "rationale": _text_from_arg(args.rationale),
        "model_name": args.model_name,
    }
    _print(_request(client, "POST", f"/feedback-materials/{args.id}/propose", json=body))


def cmd_material_doctor(args, cfg, client):
    paths = _load_live_openapi_paths(client)
    checks = [
        ("GET", "/feedback-materials"),
        ("GET", "/feedback-materials/{id}"),
        ("POST", "/feedback-materials/{id}/propose"),
        ("POST", "/feedback-materials/{id}/archive"),
        ("POST", "/feedback-materials/{id}/restore"),
    ]
    rows = []
    for method, path in checks:
        live_path = _api_prefix_path(path)
        if paths is None:
            supported = None
            methods = []
        else:
            route = paths.get(live_path)
            methods = sorted(route.keys()) if isinstance(route, dict) else []
            supported = method.lower() in methods
        rows.append({
            "method": method,
            "path": live_path,
            "supported": supported,
            "live_methods": methods,
        })
    _print({
        "openapi_available": paths is not None,
        "route_checks": rows,
        "diagnosis": (
            "若 propose=false 但本地 vangogh 源码存在 feedback_materials.propose 路由，"
            "说明运行中的 vangogh-admin 需要重启到最新代码。"
        ),
    })


def cmd_material_archive(args, cfg, client):
    _confirm_prod(cfg)
    body = {
        "reviewer": args.reviewer or _default_actor(cfg),
        "reason": args.reason,
    }
    _print(_request(client, "POST", f"/feedback-materials/{args.id}/archive", json=body))


def cmd_material_restore(args, cfg, client):
    _confirm_prod(cfg)
    _print(_request(client, "POST", f"/feedback-materials/{args.id}/restore"))


# --------------- proposals ---------------

def cmd_proposal_list(args, cfg, client):
    params = {}
    if args.target_kind:
        params["target_kind"] = args.target_kind
    statuses = _split_csv(args.status)
    if len(statuses) > 1:
        results: list[dict] = []
        for s in statuses:
            one_params = {**params, "status": s}
            results.extend(_request(client, "GET", "/change-proposals", params=one_params))
        _print(results)
        return
    if statuses:
        params["status"] = statuses[0]
    _print(_request(client, "GET", "/change-proposals", params=params))


def cmd_proposal_get(args, cfg, client):
    _print(_request(client, "GET", f"/change-proposals/{args.id}"))


def cmd_proposal_create(args, cfg, client):
    _confirm_prod(cfg)
    body = {
        "target_kind": args.target_kind,
        "target_code": args.target_code,
        "kind": args.kind,
        "summary": _text_from_arg(args.summary),
    }
    if args.base_payload:
        body["base_payload"] = _payload_from_arg(args.base_payload)
    _print(_request(client, "POST", "/change-proposals", json=body))


def _path_from_arg(raw: str | None) -> Path | None:
    """CLI 传进来的文件路径，支持 `@/path` 与裸路径两种写法。None/空 → None。"""
    return path_from_arg(raw)


def _text_from_arg(raw: str | None) -> str | None:
    """长文本参数（rationale / change_summary / summary）支持 `@/path` 读文件，其余原样返回。

    不展开时 `@/tmp/x.txt` 会作为字面量写进提案，不报错、版本快照还改不掉，所以文件
    读不到直接退出而不是降级成字面量。
    """
    # 只认路径形态（@/ @~ @./ @../），`@张三 请审核` 这类 @提及照常当正文
    if not raw or not ATFILE_RE.match(raw):
        return raw
    path = _path_from_arg(raw)
    if not path.is_file():
        sys.stderr.write(f"{raw} 指向的文件不存在；长文本参数的 @path 必须是可读文件\n")
        sys.exit(2)
    return path.read_text("utf-8")


def _payload_from_arg(p: str) -> dict[str, Any]:
    if p.startswith("@"):
        return json.loads(_path_from_arg(p).read_text("utf-8"))
    return json.loads(p)


def cmd_proposal_add_revision(args, cfg, client):
    _confirm_prod(cfg)
    body = {
        "source": args.source,
        "author": args.author or _default_actor(cfg),
        "payload": _payload_from_arg(args.payload),
        "rationale": _text_from_arg(args.rationale),
        "model_name": args.model_name,
    }
    _print(_request(client, "POST", f"/change-proposals/{args.id}/revisions", json=body))


def _split_csv(s: str | None) -> list[str]:
    if not s:
        return []
    return [x.strip() for x in s.split(",") if x.strip()]


def _fetch_introspect(client, name: str) -> dict[str, Any]:
    """拉一张业务库表的完整 introspect 响应（含 schema / columns）；空 columns 直接 die。"""
    resp = _request(client, "GET", f"/_introspect/duckdb/tables/{name}")
    cols = resp.get("columns") or []
    if not cols:
        sys.stderr.write(
            f"introspect {name} 返回空 columns；"
            f"请检查表名是否在 business_duckdb.allowed_schemas 内。\n"
        )
        sys.exit(2)
    return resp


def _fetch_column_comments(client, name: str) -> dict[str, str]:
    """从业务库 duckdb_columns().comment 拉每列注解。

    服务端 ``/_introspect/duckdb/tables/<t>`` 只反射 information_schema，丢弃
    ``COMMENT ON COLUMN``；这里走 ad-hoc 只读 SQL 兜底，返回 ``{column_name: comment}``，
    只收非空注解，方便调用方 ``setdefault``-style 合并。
    """
    body = {
        "sql": (
            "SELECT column_name, comment FROM duckdb_columns() "
            f"WHERE table_name = '{name}' AND comment IS NOT NULL AND comment <> ''"
        ),
        "limit": 5000,
    }
    try:
        resp = _request(client, "POST", "/_introspect/duckdb/query", json=body)
    except RequestFailedError:
        # ad-hoc query 权限缺失 / 接口未上线时静默回退到无注解，调用方不应中断
        sys.stderr.write(
            f"[vangogh_admin] duckdb_columns().comment 探查失败，cn_name 将留空；"
            f"请确认 token 有 business_db.read.duckdb.query 权限或服务端已更新。\n"
        )
        return {}
    return {row[0]: row[1] for row in (resp.get("rows") or []) if row[1]}


def _synthesize_role_pack_version_payload(args, client) -> dict[str, Any]:
    """按 ComposeVersionReq schema (extra=forbid) 拼 payload。

    table_acl 三选一：
      - --tables-acl @file.json：完整 TableAclEntry 列表（可带 denied_columns / row_filter_sql）
      - --tables n1,n2：授权这些表（默认全列可查）；配 --deny-columns 指定禁列
      - 都不传：空列表（该角色无任何表访问权限）
    """
    if not args.version:
        sys.stderr.write("--target-kind role_pack_version 需要 --version（例 2026.06.05.1）\n")
        sys.exit(2)
    if not re.fullmatch(r"\d{4}\.\d{2}\.\d{2}\.\d+", args.version):
        sys.stderr.write(
            f"--version={args.version!r} 不符合日期版本号规范 YYYY.MM.DD.N（例 2026.06.05.1）；"
            "禁用 0.1.0 这类语义化版本。\n"
        )
        sys.exit(2)
    role_code = args.role_code or args.target_code
    if not role_code:
        sys.stderr.write("--target-kind role_pack_version 需要 --role-code 或 --target-code\n")
        sys.exit(2)
    sp_code = args.system_prompt or f"{role_code}__system_prompt"
    payload: dict[str, Any] = {
        "version": args.version,
        "system_prompt_code": sp_code,
        "method_codes": _split_csv(args.methods),
        "sql_template_codes": _split_csv(args.sql_templates),
        "metric_codes": _split_csv(args.metrics),
        "workflow_codes": _split_csv(args.workflows),
        "table_acl": _synthesize_table_acl(args, client),
    }
    if args.change_summary:
        payload["change_summary"] = _text_from_arg(args.change_summary)
    return payload


def _parse_deny_columns(raw: str | None) -> dict[str, list[str]]:
    """解析 --deny-columns "表1:列a,列b 表2:列c" → {表: [列...]}。

    空格分隔多张表，冒号左边是表名、右边是逗号分隔的列名（不带 `!` 前缀，
    平台侧会归一化）。
    """
    out: dict[str, list[str]] = {}
    for chunk in (raw or "").split():
        table, _, cols = chunk.partition(":")
        table = table.strip()
        if not table:
            continue
        out.setdefault(table, []).extend(_split_csv(cols))
    return out


def _synthesize_table_acl(args, client) -> list[dict[str, Any]]:
    """授权 --tables 列出的表；禁列走 --deny-columns，**不**再自动灌全列。

    为什么不灌全列：列权限是**黑名单**语义（只有 "!列名" 生效），把真实全列写进
    allowed_columns 既不收窄任何权限，又会让运营在提案 diff 里误以为那是一份经过
    挑选的白名单；业务库加一列还会让同样的命令产出不同 payload，破坏幂等。
    平台现在也会直接 422 拒绝这种正向清单。
    """
    if args.tables_acl:
        return _payload_from_arg(args.tables_acl)
    names = _split_csv(args.tables)
    if not names:
        return []
    deny = _parse_deny_columns(args.deny_columns)
    unknown = set(deny) - set(names)
    if unknown:
        sys.stderr.write(
            f"--deny-columns 提到了不在 --tables 里的表：{sorted(unknown)}\n"
        )
        sys.exit(2)
    return [
        {
            "table_name": name,
            "denied_columns": deny.get(name, []),
            "row_filter_sql": None,
        }
        for name in names
    ]


def _synthesize_table_doc_payload(args, client) -> dict[str, Any]:
    if not args.table:
        sys.stderr.write("--target-kind table_doc 需要 --table\n")
        sys.exit(2)
    if not args.description:
        sys.stderr.write("--target-kind table_doc 需要 --description\n")
        sys.exit(2)
    payload: dict[str, Any] = {
        "table_name": args.table,
        "description": args.description,
    }
    if args.sensitivity:
        payload["sensitivity"] = args.sensitivity
    if args.schema_name:
        payload["schema_name"] = args.schema_name
    if args.auto_fetch_columns:
        resp = _fetch_introspect(client, args.table)
        cols = resp["columns"]
        # introspect 不带 COMMENT，这里补一次 duckdb_columns().comment 合并到 cn_name
        if not getattr(args, "skip_comment_fetch", False):
            comments = _fetch_column_comments(client, args.table)
            for c in cols:
                if comments.get(c["name"]) and not c.get("cn_name"):
                    c["cn_name"] = comments[c["name"]]
        payload["columns_json"] = cols
        # kind=new apply 必填 schema_name；introspect 返回的 schema 即对应库名
        payload.setdefault("schema_name", resp.get("schema"))
    elif args.columns_json:
        payload["columns_json"] = _payload_from_arg(args.columns_json)
    return payload


def _synthesize_role_pack_meta_payload(args) -> dict[str, Any]:
    """role_pack_meta：name / description 至少给一个。

    便利写法：
      --description "<text>"   改路由摘要 / 角色定位文案
      --name        "<text>"   改角色显示名
      --description-file @file 从文件读 description（适合多行文本）
    """
    description = args.description
    if getattr(args, "description_file", None):
        if description is not None:
            sys.stderr.write("--description 与 --description-file 二选一\n")
            sys.exit(2)
        # --description-file 永远当文件路径（与 --payload 的 @ 前缀语义不同）；
        # role_pack_meta 的 description 是多行 markdown，从文件读更直观。
        description = Path(args.description_file).read_text("utf-8")
    name = args.name
    if description is None and not name:
        sys.stderr.write(
            "--target-kind role_pack_meta 需要 --description / --description-file / --name 至少一个\n"
        )
        sys.exit(2)
    payload: dict[str, Any] = {}
    if name:
        payload["name"] = name
    if description is not None:
        payload["description"] = description
    return payload


def _synthesize_payload(args, client) -> dict[str, Any]:
    """优先 --payload；否则按 target_kind 走专用便利参数拼装路径。"""
    if args.payload:
        return _payload_from_arg(args.payload)
    if args.target_kind == "role_pack_version":
        return _synthesize_role_pack_version_payload(args, client)
    if args.target_kind == "role_pack_meta":
        return _synthesize_role_pack_meta_payload(args)
    if args.target_kind == "table_doc":
        return _synthesize_table_doc_payload(args, client)
    sys.stderr.write(
        f"--target-kind={args.target_kind} 必须传 --payload @<file>.json\n"
    )
    sys.exit(2)


def _auto_summary(args, target_code: str) -> str:
    """未传 --summary 时按 target_kind 兜底，避免提案在后台显示 (null)。"""
    if args.target_kind == "role_pack_version":
        return f"新增 {target_code} 角色包 v{args.version} 草稿版本"
    if args.target_kind == "role_pack_meta":
        changed = []
        if args.name:
            changed.append("name")
        # description="" 是合法清空意图，必须按 is-not-None 判定而非 truthiness
        if args.description is not None or getattr(args, "description_file", None):
            changed.append("description")
        return f"修改 {target_code} 角色包元数据（{'/'.join(changed) or '?'}）"
    if args.target_kind == "table_doc":
        return f"新增 table_doc {args.table or target_code}"
    return f"{args.kind} {args.target_kind} {target_code}"


def cmd_proposal_new(args, cfg, client):
    """一步建 proposal + 加 revision，方便萃取场景。

    payload 来源（优先级从高到低）：
      1) --payload @<file>.json
      2) --target-kind role_pack_version 的便利参数（--version / --role-code / --methods 等）
      3) --target-kind table_doc 的便利参数（--table / --auto-fetch-columns 等）
    """
    _confirm_prod(cfg)
    payload = _synthesize_payload(args, client)
    target_code = (
        args.target_code
        or args.role_code
        or payload.get("code")
        or payload.get("table_name")
    )
    if not target_code:
        sys.stderr.write(
            "无法推导 target_code：payload 中无 code/table_name，"
            "且未传 --target-code / --role-code\n"
        )
        sys.exit(2)
    summary = _text_from_arg(args.summary) or _auto_summary(args, target_code)
    body = {
        "target_kind": args.target_kind,
        "target_code": target_code,
        "kind": args.kind,
        "summary": summary,
    }
    if args.base_payload:
        body["base_payload"] = _payload_from_arg(args.base_payload)
    proposal = _request(client, "POST", "/change-proposals", json=body)
    rev = _request(client, "POST", f"/change-proposals/{proposal['id']}/revisions", json={
        "source": args.source or cfg.get("defaults", {}).get("default_source") or "agent",
        "author": args.author or _default_actor(cfg),
        "payload": payload,
        "rationale": _text_from_arg(args.rationale),
        "model_name": args.model_name,
    })
    _print({"proposal": proposal, "revision": rev})


# --------------- argparse ---------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser("vangogh_admin")
    sub = p.add_subparsers(dest="group", required=True)

    sub.add_parser(
        "whoami", help="确认当前令牌身份与角色域（绑定角色包 / 全量视角）"
    ).set_defaults(func=cmd_whoami)

    inv = sub.add_parser("inventory")
    inv_sub = inv.add_subparsers(dest="cmd", required=True)
    inv_sub.add_parser("overview").set_defaults(func=cmd_inventory_overview)
    s = inv_sub.add_parser("list"); s.add_argument("kind"); s.add_argument("--stale", action="store_true"); s.add_argument("--search"); s.set_defaults(func=cmd_inventory_list)
    s = inv_sub.add_parser("detail"); s.add_argument("kind"); s.add_argument("code"); s.set_defaults(func=cmd_inventory_detail)
    s = inv_sub.add_parser("role-pack"); s.add_argument("code"); s.set_defaults(func=cmd_inventory_role_pack)
    s = inv_sub.add_parser("manifest"); s.add_argument("code"); s.add_argument("version"); s.set_defaults(func=cmd_inventory_manifest)
    s = inv_sub.add_parser("system-agents"); s.add_argument("--name"); s.add_argument("--status", choices=("active", "draft", "archived", "all"), default="active"); s.add_argument("--group", action="store_true", help="按 name 聚合，给出 active+drafts+archived 概览"); s.set_defaults(func=cmd_inventory_system_agents)
    s = inv_sub.add_parser("system-agent"); s.add_argument("id", type=int); s.set_defaults(func=cmd_inventory_system_agent_detail)
    s = inv_sub.add_parser("introspect", help="业务库只读 schema 探查（不写 tables_meta）"); s.add_argument("table"); s.add_argument("--columns-only", action="store_true", help="只输出 columns 数组，省去外层 {name, schema, source}，可直接管道到 table_doc payload"); s.set_defaults(func=cmd_inventory_introspect)
    s = inv_sub.add_parser("list-tables", help="列出业务库 allowed_schemas 内全部表（只读）")
    s.add_argument("--schema", help="只看指定 schema")
    s.add_argument("--names-only", action="store_true", help="仅输出表名数组，便于管道")
    s.set_defaults(func=cmd_inventory_list_tables)
    s = inv_sub.add_parser("query", help="对业务库跑只读 SQL；需 duckdb.query 权限，每次调用都落审计")
    s.add_argument("--sql", required=True, help="SQL 文本或 @file.sql")
    s.add_argument("--limit", type=int, help="行数上限；不传则用服务端 business_duckdb.row_limit")
    s.add_argument("--csv", action="store_true", help="按 CSV 输出 stdout，便于直接贴回")
    s.set_defaults(func=cmd_inventory_query)

    s = inv_sub.add_parser(
        "audit-role",
        help="按治理清单（scripts/governance_checklist.yaml）体检角色包，含资产重复 / 引用健全 / 内容卫生；"
             "--all 出全部角色的横向排序表 + 不归属任何角色的平台级发现",
    )
    s.add_argument("code", nargs="?", help="角色包 code；与 --all 二选一")
    s.add_argument("--all", action="store_true", help="体检全部角色包：体量指标与 error/warn/info 计数 + 平台级发现明细")
    s.add_argument("--checklist", help="治理清单 YAML 路径（@file 或裸路径），缺省读 scripts/governance_checklist.yaml")
    s.add_argument("--json", action="store_true", help="输出原始 JSON（含 metrics / findings / manual_checklist）")
    s.set_defaults(func=cmd_inventory_audit_role)

    fb = sub.add_parser("feedback")
    fb_sub = fb.add_subparsers(dest="cmd", required=True)
    s = fb_sub.add_parser("list"); s.add_argument("--status"); s.set_defaults(func=cmd_feedback_list)
    s = fb_sub.add_parser("get"); s.add_argument("id", type=int); s.set_defaults(func=cmd_feedback_get)
    fb_sub.add_parser("unfinished-proposals").set_defaults(func=cmd_feedback_unfinished_proposals)

    mt = sub.add_parser("material")
    mt_sub = mt.add_subparsers(dest="cmd", required=True)
    s = mt_sub.add_parser("list"); s.add_argument("--status", choices=("available", "consumed", "archived")); s.add_argument("--target-kind"); s.add_argument("--limit", type=int); s.set_defaults(func=cmd_material_list)
    s = mt_sub.add_parser("get"); s.add_argument("id", type=int); s.set_defaults(func=cmd_material_get)
    s = mt_sub.add_parser("propose"); s.add_argument("id", type=int); s.add_argument("--target-kind", required=True); s.add_argument("--target-code", required=True); s.add_argument("--kind", choices=("new", "update"), required=True); s.add_argument("--payload", required=True); s.add_argument("--rationale", help="修订理由；长文本用 @path 读文件"); s.add_argument("--author"); s.add_argument("--model-name"); s.set_defaults(func=cmd_material_propose)
    mt_sub.add_parser("doctor").set_defaults(func=cmd_material_doctor)
    s = mt_sub.add_parser("archive"); s.add_argument("id", type=int); s.add_argument("--reason"); s.add_argument("--reviewer"); s.set_defaults(func=cmd_material_archive)
    s = mt_sub.add_parser("restore"); s.add_argument("id", type=int); s.set_defaults(func=cmd_material_restore)

    pr = sub.add_parser("propose")
    pr_sub = pr.add_subparsers(dest="cmd", required=True)
    s = pr_sub.add_parser("list"); s.add_argument("--status"); s.add_argument("--target-kind"); s.set_defaults(func=cmd_proposal_list)
    s = pr_sub.add_parser("get"); s.add_argument("id", type=int); s.set_defaults(func=cmd_proposal_get)
    s = pr_sub.add_parser("create"); s.add_argument("--target-kind", required=True); s.add_argument("--target-code", required=True); s.add_argument("--kind", choices=("new", "update"), required=True); s.add_argument("--summary"); s.add_argument("--base-payload"); s.set_defaults(func=cmd_proposal_create)
    s = pr_sub.add_parser("add-revision"); s.add_argument("id", type=int); s.add_argument("--source", default="agent", choices=("agent", "human")); s.add_argument("--author"); s.add_argument("--payload", required=True); s.add_argument("--rationale", help="修订理由；长文本用 @path 读文件"); s.add_argument("--model-name"); s.set_defaults(func=cmd_proposal_add_revision)
    s = pr_sub.add_parser("new")
    s.add_argument("--target-kind", required=True)
    s.add_argument("--target-code")
    s.add_argument("--kind", choices=("new", "update"), required=True)
    s.add_argument("--payload", help="payload 文件 @path 或 JSON 串；与 role_pack_version / table_doc 便利参数二选一")
    s.add_argument("--summary")
    s.add_argument("--rationale", help="修订理由；长文本用 @path 读文件")
    s.add_argument("--source")
    s.add_argument("--author")
    s.add_argument("--model-name")
    s.add_argument("--base-payload")
    # role_pack_version 便利参数
    s.add_argument("--role-code", help="role_pack_version: 作 target_code 并自动派生 system_prompt_code=<role>__system_prompt")
    s.add_argument("--version", help="role_pack_version: 版本号，强制日期类 YYYY.MM.DD.N (例 2026.06.05.1)；禁用 0.1.0 这类语义化版本")
    s.add_argument("--system-prompt", help="role_pack_version: 覆盖默认派生的 system_prompt_code")
    s.add_argument("--methods", help="role_pack_version: method codes，逗号分隔")
    s.add_argument("--sql-templates", help="role_pack_version: sql_template codes，逗号分隔")
    s.add_argument("--metrics", help="role_pack_version: metric codes，逗号分隔")
    s.add_argument("--workflows", help="role_pack_version: workflow codes，逗号分隔")
    s.add_argument("--tables", help="role_pack_version: 表名列表（逗号分隔）；授权这些表，默认全列可查")
    s.add_argument(
        "--deny-columns",
        help='role_pack_version: 禁查列，格式 "表1:列a,列b 表2:列c"（列名不带 !，平台归一化）',
    )
    s.add_argument("--tables-acl", help="role_pack_version: 精细 ACL JSON 文件 @path，覆盖 --tables 的自动行为")
    s.add_argument("--change-summary", help="role_pack_version: 写入 manifest 的 change_summary 字段；长文本用 @path 读文件")
    # table_doc 便利参数（--description 与 role_pack_meta 共用）
    s.add_argument("--table", help="table_doc: 表名（等同 payload.table_name）")
    s.add_argument("--description", help="table_doc / role_pack_meta: description 字段（单行）")
    s.add_argument("--sensitivity", choices=("public", "internal", "sensitive"), help="table_doc: sensitivity 字段")
    s.add_argument("--schema-name", help="table_doc: schema_name 字段；kind=new 必填（--auto-fetch-columns 会自动用 introspect.schema 填充）")
    s.add_argument("--columns-json", help="table_doc: 手贴 columns_json @path 或 JSON 串")
    s.add_argument("--auto-fetch-columns", action="store_true", help="table_doc: 自动调 /_introspect 拉 columns_json，并把 introspect.schema 填到 schema_name；默认同时合并 duckdb_columns().comment 到 cn_name")
    s.add_argument("--skip-comment-fetch", action="store_true", help="table_doc: 与 --auto-fetch-columns 配合，跳过 duckdb_columns().comment 合并；仅当探查接口无权限或注解需后置补时使用")
    # role_pack_meta 便利参数
    s.add_argument("--name", help="role_pack_meta: 角色显示名（1-128 字符）")
    s.add_argument("--description-file", help="role_pack_meta: 从文件读 description（适合多行路由摘要），与 --description 二选一")
    s.set_defaults(func=cmd_proposal_new)

    return p


def main() -> None:
    args = build_parser().parse_args()
    cfg = _load_config()
    with _client(cfg) as client:
        try:
            args.func(args, cfg, client)
        except RequestFailedError:
            sys.exit(1)  # 错误详情 _request 已写到 stderr


if __name__ == "__main__":
    main()
