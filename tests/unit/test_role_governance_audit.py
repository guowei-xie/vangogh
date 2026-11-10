"""角色治理体检（``inventory audit-role``）回归测试。

``audit.py`` / ``vangogh_admin.py`` 随 skill 发布、不在 ``vangogh`` 包内，按文件路径动态加载。
体检逻辑接受注入式 ``request_get``，这里用内存版喂一个虚构角色包，无需真实后台。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

_SCRIPTS = Path(__file__).resolve().parents[2] / "skills" / "vangogh-operate" / "scripts"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


admin = _load("vangogh_admin_governance_under_test", "vangogh_admin.py")
# 用 vangogh_admin 自己 import 的那份 audit，RequestFailedError 等类型才是同一个对象
audit = sys.modules["audit"]

ROLE = "demo-role"
VERSION = "2026.01.01.1"

SLIM_PROMPT = """# 演示角色（demo-role）
你是演示角色。边界：其他问题请改用别的角色。

## 数据资产
- 演示事实表（demo_fact）：订单粒度。列级口径以 `references/tables.md` 为准。

## 口径红线（违反即结论错误）
1. 收入只认复购金额（[[mq_demo_revenue]]）。
2. 月份轴不可混用（[[mth_demo_axis]]）。

## 资产路由
| 用户在问 | 指标 | 方法 | SQL 模板 |
|---|---|---|---|
| 月度收入 | [[mq_demo_revenue]] | [[mth_demo_axis]] | [[sql_demo_monthly]] |

## 输出规范
- 结论先行。
"""


def _manifest(**overrides: Any) -> dict[str, Any]:
    m: dict[str, Any] = {
        "system_prompt_code": f"{ROLE}__system_prompt",
        "metric_codes": ["mq_demo_revenue"],
        "method_codes": ["mth_demo_axis"],
        "methods": [{"id": "mth_demo_axis", "description": "按月份轴汇总"}],
        "sql_templates": [{"id": "sql_demo_monthly", "sql": "SELECT 1 FROM demo_fact"}],
        "workflows": [],
        "table_acl": [{"table_name": "demo_fact"}],
    }
    m.update(overrides)
    return m


# 后台现存资产（code → enabled）与数据源；用例按需覆盖
LIVE_ASSETS = {
    "/metrics": {"mq_demo_revenue": True, "mq_demo_orphan": True, "mq_demo_used_by_wf": True},
    "/methods": {"mth_demo_axis": True},
    "/sql-templates": {"sql_demo_monthly": True},
    "/workflows": {"wf_demo": True},
}
TABLES_META = [{"name": "demo_fact", "source_code": None}, {"name": "demo_remote", "source_code": "demo_src"}]
BUSINESS_DB = [{"name": "demo_fact", "schema": "main"}]
SOURCES = {"sources": [{"code": "demo_src", "enabled": True}]}


def make_request_get(
    prompt: str,
    manifest: dict[str, Any] | None = None,
    versions: list[dict[str, Any]] | None = None,
    *,
    live_assets: dict[str, dict[str, bool]] | None = None,
    tables_meta: list[dict[str, Any]] | None = None,
    business_db: list[dict[str, Any]] | None = None,
    sources: dict[str, Any] | None = None,
    remote_tables: list[str] | None = None,
    remote_me_has_tables: bool = True,
    business_views: tuple[str, ...] = (),
    asset_details: dict[str, dict[str, Any]] | None = None,
    fail_paths: tuple[str, ...] = (),
):
    manifest = manifest if manifest is not None else _manifest()
    versions = versions if versions is not None else [{"version": VERSION, "stale_refs": [], "stale_ref_count": 0}]
    live_assets = live_assets if live_assets is not None else LIVE_ASSETS
    prompt_row = {"id": 7, "code": f"{ROLE}__system_prompt"}

    remote_tables = ["demo_remote"] if remote_tables is None else remote_tables
    asset_details = asset_details or {}

    def request_get(path: str) -> Any:
        if path in fail_paths:
            raise audit.RequestFailedError(503)  # 与 vangogh_admin._request 的失败形态一致
        # 与后台一致：默认列表只给在用资产，?archived=true 只给已停用的
        base, _, query = path.partition("?")
        if base in live_assets:
            want_enabled = query != "archived=true"
            return [{"id": c, "code": c, "enabled": e} for c, e in live_assets[base].items() if e == want_enabled]
        if path in asset_details:
            return asset_details[path]
        if path == "/tables":
            return TABLES_META if tables_meta is None else tables_meta
        if path == "/_introspect/duckdb/tables":
            return BUSINESS_DB if business_db is None else business_db
        if path.startswith("/_introspect/duckdb/tables/"):
            name = path.rsplit("/", 1)[1]
            if name in business_views:
                return {"name": name, "columns": [{"name": "c"}]}
            raise audit.RequestFailedError(404)
        if path == "/_introspect/sources":
            return SOURCES if sources is None else sources
        if path.startswith("/_introspect/sources/") and path.endswith("/health"):
            return {"me": {"tables": remote_tables} if remote_me_has_tables else {"app_code": "x"}}
        if path.startswith("/_introspect/sources/") and path.endswith("/tables"):
            return {"tables": [{"name": t} for t in remote_tables], "local_only": []}
        if path == "/system-prompts":
            return [prompt_row]
        if path == "/system-prompts/7":
            return {**prompt_row, "content": prompt}
        if path == "/role-packs":
            return [{"code": ROLE}]
        if path == f"/role-packs/{ROLE}":
            return {"code": ROLE, "current_version": VERSION, "versions": versions}
        if path == f"/role-packs/{ROLE}/versions/{VERSION}/manifest":
            return manifest
        return None

    return request_get


def _categories(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {f["category"].split("_", 1)[1]: f for f in result["findings"]}


def _run(prompt: str, **kw: Any) -> dict[str, Any]:
    return audit.audit_role_governance(make_request_get(prompt, **kw), ROLE)


def test_bundled_checklist_loads_and_every_auto_item_has_a_detector():
    items = audit.load_governance_checklist(None)
    assert items
    for item in items:
        if item["mode"] == "auto":
            assert item["detector"] in audit.GOVERNANCE_DETECTORS or item["detector"] in audit.PLATFORM_AUDITS


def test_slim_prompt_has_no_findings():
    result = _run(SLIM_PROMPT)
    assert result["findings"] == []
    assert result["metrics"]["prompt_source"] == "live"
    assert result["manual_checklist"], "manual 条目应原样进入核对清单"


def test_oversize_prompt_escalates_by_threshold():
    warn = _categories(_run(SLIM_PROMPT + "x" * 5000))["prompt_size"]
    assert warn["severity"] == "warn"
    error = _categories(_run(SLIM_PROMPT + "x" * 10000))["prompt_size"]
    assert error["severity"] == "error"


def test_inline_sql_and_table_headings_reported():
    prompt = SLIM_PROMPT + "\n### `demo_fact`（演示事实表）\n- col_a：说明\n\n```sql\nSELECT a FROM demo_fact\n```\n"
    cats = _categories(_run(prompt))
    assert cats["inline_sql"]["evidence"][0]["select_count"] == 1
    assert cats["inline_table_doc"]["evidence"][0]["tables_as_headings"] == ["demo_fact"]


def test_hardcoded_observation_ignores_inline_code():
    assert "hardcoded_observation" not in _categories(_run(SLIM_PROMPT + "\n示例：`WHERE dt = '20260101'`\n"))
    hit = _categories(_run(SLIM_PROMPT + "\n截至 2026-03 共 5,970,890 单，占比 12.34%。\n"))
    assert hit["hardcoded_observation"]["evidence"][0]["counts"] == {
        "year_month": 1, "large_number": 1, "decimal_percent": 1,
    }


def test_ref_not_in_pack_is_error_but_prefix_wildcard_is_not():
    cats = _categories(_run(SLIM_PROMPT + "\n另见 [[mth_demo_missing]]，前缀写法 `mq_demo_*` 不算引用。\n"))
    f = cats["ref_not_in_pack"]
    assert f["severity"] == "error"
    assert f["evidence"][0]["refs_not_bound"] == ["mth_demo_missing"]


def test_unrouted_asset_reported_unless_referenced_by_another_asset():
    manifest = _manifest(metric_codes=["mq_demo_revenue", "mq_demo_orphan", "mq_demo_used_by_wf"],
                         workflows=[{"id": "wf_demo", "workflow_md": "用到 [[mq_demo_used_by_wf]]"}])
    prompt = SLIM_PROMPT + "\n| 诊断 | — | — | [[wf_demo]] |\n"
    unrouted = _categories(_run(prompt, manifest=manifest))["bound_asset_unrouted"]["evidence"][0]["unrouted"]
    assert unrouted == {"metric": ["mq_demo_orphan"]}


def test_routing_table_required_only_when_assets_bound():
    no_table = SLIM_PROMPT.split("## 资产路由")[0]
    assert "routing_table" in _categories(_run(no_table))
    empty = _manifest(metric_codes=[], method_codes=[], methods=[], sql_templates=[])
    assert "routing_table" not in _categories(_run(no_table, manifest=empty))


def test_atfile_literal_and_stale_ref_on_current_version():
    versions = [{
        "version": VERSION,
        "change_summary": "@/tmp/change_summary.txt",
        "stale_refs": [{"kind": "method", "code": "mth_demo_axis", "reason": "content_changed"}],
        "stale_ref_count": 1,
    }]
    cats = _categories(_run(SLIM_PROMPT, versions=versions))
    assert cats["atfile_literal"]["evidence"][0] == {"field": "change_summary", "version": VERSION}
    assert cats["stale_ref"]["evidence"][0]["refs"][0]["code"] == "mth_demo_axis"


def test_existence_all_present_passes():
    manifest = _manifest(table_acl=[{"table_name": "demo_fact"}, {"table_name": "demo_remote"}])
    assert "ref_existence" not in _categories(_run(SLIM_PROMPT, manifest=manifest))


def test_existence_reports_missing_and_disabled_assets():
    live = {**LIVE_ASSETS, "/methods": {"mth_demo_axis": False}, "/sql-templates": {}}
    result = _run(SLIM_PROMPT + "\n另见 [[mq_demo_ghost]]\n", live_assets=live)
    hits = [f for f in result["findings"] if f["category"].endswith("ref_existence")]
    by_sev = {f["severity"]: f["evidence"][0] for f in hits}
    assert by_sev["error"]["missing"] == {"sql_template": ["sql_demo_monthly"], "prompt_ref": ["mq_demo_ghost"]}
    assert by_sev["warn"]["disabled"] == {"method": ["mth_demo_axis"]}


def test_existence_reports_missing_data_sources():
    manifest = _manifest(table_acl=[
        {"table_name": "demo_fact"}, {"table_name": "demo_remote"},
        {"table_name": "demo_unregistered"}, {"table_name": "demo_gone_local"},
    ])
    tables_meta = TABLES_META + [{"name": "demo_gone_local", "source_code": None}]
    f = _categories(_run(SLIM_PROMPT, manifest=manifest, tables_meta=tables_meta, remote_tables=[]))
    assert f["ref_existence"]["evidence"][0]["missing"] == {
        "table_meta": ["demo_unregistered"],
        "business_db_table": ["demo_gone_local"],
        "remote_table": ["demo_src.demo_remote"],
    }
    gone_src = _categories(_run(SLIM_PROMPT, manifest=_manifest(table_acl=[{"table_name": "demo_remote"}]),
                                sources={"sources": [{"code": "other", "enabled": True}]}))
    assert gone_src["ref_existence"]["evidence"][0]["missing"] == {"data_source": ["demo_src（demo_remote）"]}


def test_existence_unreachable_remote_is_unverified_not_pass():
    manifest = _manifest(table_acl=[{"table_name": "demo_remote"}])
    result = _run(SLIM_PROMPT, manifest=manifest, fail_paths=(
        "/_introspect/sources/demo_src/health", "/_introspect/sources/demo_src/tables",
    ))
    hit = _categories(result)["ref_existence"]
    assert hit["severity"] == "warn"
    assert hit["evidence"][0]["unverified"] == [{"check": "远端可查表", "source": "demo_src", "table": "demo_remote"}]


def _write_checklist(tmp_path: Path, items: list[dict[str, Any]]) -> Path:
    p = tmp_path / "checklist.yaml"
    p.write_text(yaml.safe_dump({"items": items}, allow_unicode=True), "utf-8")
    return p


def _item(**kw: Any) -> dict[str, Any]:
    base = {"id": "T01", "title": "t", "why": "w", "severity": "warn", "remedy": "r",
            "check": {"auto": "prompt_size"}}
    base.update(kw)
    return base


def test_checklist_unknown_detector_raises(tmp_path):
    with pytest.raises(ValueError, match="未注册的 detector"):
        audit.load_governance_checklist(_write_checklist(tmp_path, [_item(check={"auto": "nope"})]))


def test_checklist_disabled_params_and_manual(tmp_path):
    path = _write_checklist(tmp_path, [
        _item(id="T01", params={"warn_chars": 10}),
        _item(id="T02", check={"manual": "人工看"}),
        _item(id="T03", check={"auto": "inline_sql"}, enabled=False),
    ])
    result = audit.audit_role_governance(
        make_request_get(SLIM_PROMPT), ROLE, checklist=audit.load_governance_checklist(path),
    )
    assert [f["category"] for f in result["findings"]] == ["T01_prompt_size"]
    assert [m["id"] for m in result["manual_checklist"]] == ["T02"]


def test_text_from_arg(tmp_path):
    f = tmp_path / "r.txt"
    f.write_text("长篇理由\n第二行", "utf-8")
    assert admin._text_from_arg(f"@{f}") == "长篇理由\n第二行"
    assert admin._text_from_arg("普通理由") == "普通理由"
    assert admin._text_from_arg(None) is None
    with pytest.raises(SystemExit):
        admin._text_from_arg(f"@{tmp_path / 'missing.txt'}")


def test_existence_remote_falls_back_to_diff_when_me_has_no_tables():
    manifest = _manifest(table_acl=[{"table_name": "demo_remote"}])
    assert "ref_existence" not in _categories(_run(SLIM_PROMPT, manifest=manifest, remote_me_has_tables=False))
    gone = _categories(_run(SLIM_PROMPT, manifest=manifest, remote_me_has_tables=False, remote_tables=[]))
    assert gone["ref_existence"]["evidence"][0]["missing"] == {"remote_table": ["demo_src.demo_remote"]}


def test_existence_business_view_probed_and_empty_list_unverified():
    manifest = _manifest(table_acl=[{"table_name": "demo_fact"}, {"table_name": "demo_view"}])
    tables_meta = TABLES_META + [{"name": "demo_view", "source_code": None}]
    ok = _run(SLIM_PROMPT, manifest=manifest, tables_meta=tables_meta, business_views=("demo_view",))
    assert "ref_existence" not in _categories(ok)
    empty = _categories(_run(SLIM_PROMPT, manifest=_manifest(), business_db=[]))["ref_existence"]
    assert empty["severity"] == "warn"
    assert empty["evidence"][0]["unverified"][0]["table"] == "demo_fact"


def test_system_prompt_codes_are_not_asset_refs():
    cats = _categories(_run(SLIM_PROMPT + "\n全局约束见 sp_demo_global 与 [[demo-role__system_prompt]]。\n"))
    assert "ref_not_in_pack" not in cats
    assert "ref_existence" not in cats


def test_code_prefix_does_not_mask_unrouted_or_headings():
    manifest = _manifest(
        sql_templates=[{"id": "sql_demo_monthly", "sql": "SELECT 1"}, {"id": "sql_demo_gmv", "sql": "SELECT 2"},
                       {"id": "sql_demo_gmv_daily", "sql": "SELECT 3"}],
        workflows=[{"id": "wf_demo", "workflow_md": "用到 [[sql_demo_gmv_daily]]"}],
    )
    live = {**LIVE_ASSETS, "/sql-templates": {"sql_demo_monthly": True, "sql_demo_gmv": True, "sql_demo_gmv_daily": True}}
    prompt = SLIM_PROMPT + "\n| 诊断 | — | — | [[wf_demo]] |\n\n### demo_fact_daily 口径\n"
    cats = _categories(_run(prompt, manifest=manifest, live_assets=live))
    assert cats["bound_asset_unrouted"]["evidence"][0]["unrouted"] == {"sql_template": ["sql_demo_gmv"]}
    assert "inline_table_doc" not in cats


def test_prose_method_text_counts_as_routing():
    manifest = _manifest(
        method_codes=["mth_demo_axis", "mth_demo_prose"],
        sql_templates=[{"id": "sql_demo_monthly", "sql": "SELECT 1"}, {"id": "sql_demo_extra", "sql": "SELECT 2"}],
    )
    live = {**LIVE_ASSETS, "/methods": {"mth_demo_axis": True, "mth_demo_prose": True},
            "/sql-templates": {"sql_demo_monthly": True, "sql_demo_extra": True}}
    details = {"/methods/mth_demo_prose": {"code": "mth_demo_prose", "content_md": "先跑 [[sql_demo_extra]]"}}
    prompt = SLIM_PROMPT + "\n另见 [[mth_demo_prose]]\n"
    cats = _categories(_run(prompt, manifest=manifest, live_assets=live, asset_details=details))
    assert "bound_asset_unrouted" not in cats


def test_redline_counts_items_under_subheadings_and_ignores_fenced_hash():
    items = "\n".join(f"{i}. 规则{i}" for i in range(1, 6))
    prompt = SLIM_PROMPT + f"\n## 硬护栏\n### 收入类\n{items}\n### 时间类\n{items}\n"
    hit = _categories(_run(prompt))["redline_index"]
    assert hit["evidence"][0]["items"] == 10
    fenced = SLIM_PROMPT + "\n```bash\n# 红线\n" + "\n".join(f"- x{i}" for i in range(12)) + "\n```\n"
    assert "redline_index" not in _categories(_run(fenced))


def test_checklist_rejects_non_mapping_item_and_bad_params(tmp_path):
    with pytest.raises(ValueError, match="不是映射"):
        audit.load_governance_checklist(_write_checklist(tmp_path, [_item(), "G05 inline_sql"]))
    with pytest.raises(ValueError, match="params 须为映射"):
        audit.load_governance_checklist(_write_checklist(tmp_path, [_item(params=[5000])]))


def test_text_from_arg_keeps_at_mentions_literal():
    assert admin._text_from_arg("@张三 请审核口径变更") == "@张三 请审核口径变更"


def test_audit_role_all_skips_failing_role(monkeypatch, capsys):
    import argparse
    import json

    inner = make_request_get(SLIM_PROMPT)

    def request_get(path: str) -> Any:
        if path == "/role-packs":
            return [{"code": ROLE}, {"code": "demo-broken"}]
        if path == "/role-packs/demo-broken":
            raise audit.RequestFailedError(403)
        return inner(path)

    monkeypatch.setattr(admin, "_make_request_get", lambda client: request_get)
    args = argparse.Namespace(code=None, all=True, checklist=None, json=True)
    admin.cmd_inventory_audit_role(args, {}, None)
    out = json.loads(capsys.readouterr().out)
    assert [r["role_code"] for r in out["rows"]] == [ROLE]
    assert out["skipped"] == [{"role_code": "demo-broken", "reason": "取数失败 HTTP 403"}]
    # 全平台引用审计要遍历所有角色包，坏掉的那个让它整体判不了——要报「无法核实」而不是静默为空
    failed = {f["category"] for f in out["platform"]["findings"] if f["evidence"][0].get("field") == "audit"}
    assert "G20_reference_health" in failed


def test_asset_health_split_between_role_and_platform():
    details = {"/methods/mth_demo_axis": {
        "id": "mth_demo_axis", "code": "mth_demo_axis", "description": "参考 https://wiki.example.com/x", "enabled": True,
    }}
    cache: dict[str, Any] = {}
    request_get = make_request_get(SLIM_PROMPT, asset_details=details)
    result = audit.audit_role_governance(request_get, ROLE, cache=cache)
    content = [f for f in result["findings"] if f["category"].startswith("G21_")]
    assert [(f["kind"], f["code"]) for f in content] == [("method", "mth_demo_axis")]
    assert content[0]["suggestion"]["checklist_item"] == "G21"
    assert "sanitized_payload" in content[0]["suggestion"], "原审计的处置材料要原样保留"
    assert not any(f["category"] == "G20_orphan" for f in result["findings"])

    platform = audit.audit_platform_unowned(
        request_get, audit.load_governance_checklist(None), cache, set(result["scope"]), [ROLE],
    )
    orphans = {f["code"] for f in platform if f["category"] == "G20_orphan"}
    assert "mq_demo_orphan" in orphans
    # 平台级一节也要带清单条目的依据与处置（曾直接透传原审计 finding）
    assert all(f["suggestion"]["why"] and f["suggestion"]["remedy"] for f in platform)
    assert not orphans & set(result["scope"])


def test_asset_health_scan_failure_is_unverified():
    result = _run(SLIM_PROMPT, fail_paths=("/metrics",))
    unverified = {f["category"]: f for f in result["findings"] if f["evidence"][0].get("field") == "audit"}
    assert set(unverified) == {"G19_asset_duplicates", "G20_reference_health", "G21_content_hygiene"}
    assert {f["severity"] for f in unverified.values()} == {"warn"}


def test_cross_kind_duplicate_owned_via_counterpart():
    # L4 跨 kind 错位：code 只有 method，对手方 sql_template 在 evidence 里
    finding = {"code": "mth_other", "evidence": [{"overlaps_with": {"kind": "sql_template", "code": "sql_demo_monthly"}}]}
    assert audit._owned_by(finding, {ROLE}, {"sql_demo_monthly"})


def test_existence_sources_404_is_unverified_not_crash():
    manifest = _manifest(table_acl=[{"table_name": "demo_remote"}])

    def request_get(path: str) -> Any:
        if path == "/_introspect/sources":
            raise audit.RequestFailedError(404)
        return inner(path)

    inner = make_request_get(SLIM_PROMPT, manifest=manifest)
    hit = _categories(audit.audit_role_governance(request_get, ROLE))["ref_existence"]
    assert hit["evidence"][0]["unverified"] == [{"check": "远程数据源列表", "table": "demo_remote"}]


def test_governance_output_carries_why_remedy_exemptions(capsys):
    # 守的坑：scenario-governance.md 说 suggestion 带 why / remedy / exemptions、manual 条目可原样转述 why，
    # 但角色侧 finding 曾只有 next_command 没有 remedy 键、manual 条目丢了 why、人类可读输出也不打 why / 豁免
    result = _run(SLIM_PROMPT + "x" * 5000)
    sug = _categories(result)["prompt_size"]["suggestion"]
    assert sug["remedy"] and sug["why"]
    assert "exemptions" in sug
    assert all(m["why"] for m in result["manual_checklist"])

    admin._emit_findings(result["findings"])
    out = capsys.readouterr().out
    assert f"why: {sug['why']}" in out
    assert f"remedy: {sug['remedy']}" in out


def test_rationale_printed_once_per_checklist_item(capsys):
    # 守的坑：同一条目命中几十条时，每条 finding 都重打整段 why / remedy，把 evidence 淹掉
    sug = {"action": "manual", "checklist_item": "G99", "why": "w", "remedy": "r", "exemptions": ["e"]}
    findings = [
        audit.make_finding(kind="method", code=f"mth_{i}", category="G99_x", severity="warn",
                           evidence=[{"i": i}], affected_role_packs=[], suggestion=dict(sug))
        for i in range(3)
    ]
    admin._emit_findings(findings)
    out = capsys.readouterr().out
    assert out.count("why: w") == 1
    assert out.count("remedy: r") == 1
    assert out.count("豁免: e") == 1


def test_manual_checklist_human_output_prints_why(monkeypatch, capsys):
    import argparse

    monkeypatch.setattr(admin, "_make_request_get", lambda client: make_request_get(SLIM_PROMPT))
    args = argparse.Namespace(code=ROLE, all=False, checklist=None, json=False)
    admin.cmd_inventory_audit_role(args, {}, None)
    manual_out = capsys.readouterr().out.split("manual_checklist", 1)[1]
    whys = [m["why"] for m in audit.load_governance_checklist(None) if m["mode"] == "manual"]
    assert whys and all(f"why: {w}" in manual_out for w in whys)
