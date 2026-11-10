"""资产全景图组装（build_graph 纯函数）：节点/边口径、版本口径、治理问题、权限裁剪。"""
from __future__ import annotations

from vangogh.admin.services.analytics.graph_usage import GraphUsage
from vangogh.admin.services.asset_graph_svc import GraphInputs, build_graph
from vangogh.admin.services.role_pack_svc import GLOBAL_SYSTEM_PROMPT_CODE
from vangogh.common.models import (
    DataApp,
    DataAppTableAcl,
    DataAppTemplate,
    MethodDef,
    MetricDef,
    RolePack,
    RolePackVersion,
    SqlTemplate,
    SystemPromptDef,
    TableAcl,
    TablesMeta,
    Token,
    TokenRolePack,
    WorkflowDef,
)


def _metric(i, code, enabled=True, h="h"):
    return MetricDef(id=i, code=code, name=f"指标{code}", enabled=enabled, content_hash=h)


def _manifest(**kw):
    m = {
        "metric_codes": [], "method_codes": [], "workflow_codes": [],
        "sql_templates": [], "table_acl": [], "asset_hashes": {},
    }
    m.update(kw)
    return m


def _inputs(**over) -> GraphInputs:
    """基线：两个角色包 fin / ops，共享指标 gmv；ops 有一个更新过的指标 ret（快照过时）。"""
    fin = RolePack(id=1, code="fin", name="财务", status="active", current_version="v1")
    ops = RolePack(id=2, code="ops", name="运营", status="active", current_version="v2")
    metrics = {
        "gmv": _metric(10, "gmv"),
        "ret": _metric(11, "ret", h="new"),
        "unused": _metric(12, "unused"),
        "old": _metric(13, "old", enabled=False),
    }
    methods = {"mth_attr": MethodDef(id=20, code="mth_attr", name="结构归因", enabled=True, content_hash="h")}
    templates = {"sql_daily": SqlTemplate(id=30, code="sql_daily", name="日报", enabled=True, content_hash="h")}
    prompts = {
        GLOBAL_SYSTEM_PROMPT_CODE: SystemPromptDef(
            id=40, code=GLOBAL_SYSTEM_PROMPT_CODE, name="全局", enabled=True, content_hash="h"
        )
    }
    workflows = {
        "wf_diag": WorkflowDef(
            id=50, code="wf_diag", name="诊断", enabled=True, content_hash="h",
            contract={"depends_on_methods": ["mth_attr"], "funnel_metrics": ["加微率"]},
            workflow_md="先算 gmv，再用 sql_daily 取数；参考 mq_ghost。",
        )
    }
    versions = [
        (RolePackVersion(id=100, role_pack_id=1, version="v1", status="released", manifest_json=_manifest(
            metric_codes=["gmv", "old"],
            sql_templates=[{"id": "sql_daily"}],
            table_acl=[{"table_name": "ads_pay", "allowed_columns": [], "row_filter_sql": None}],
            asset_hashes={"metric": {"gmv": "h", "old": "h"}, "sql_template": {"sql_daily": "h"}},
        )), fin),
        (RolePackVersion(id=200, role_pack_id=2, version="v2", status="released", manifest_json=_manifest(
            metric_codes=["gmv", "ret"], method_codes=["mth_attr"], workflow_codes=["wf_diag"],
            table_acl=[{"table_name": "ads_pay", "allowed_columns": ["!phone"], "row_filter_sql": None}],
            asset_hashes={"metric": {"gmv": "h", "ret": "old"}, "method": {"mth_attr": "h"},
                          "workflow": {"wf_diag": "h"}},
        )), ops),
        # 比 v2 新的草稿：多引用了 unused
        (RolePackVersion(id=201, role_pack_id=2, version="v3", status="draft", manifest_json=_manifest(
            metric_codes=["gmv", "unused"],
        )), ops),
    ]
    base = dict(
        role_packs=[fin, ops],
        versions=versions,
        pinned_set=set(),
        assets={
            "metric": metrics, "method": methods, "sql_template": templates,
            "system_prompt": prompts, "workflow": workflows,
        },
        tables={
            "ads_pay": TablesMeta(name="ads_pay", columns_json=[{}, {}], sensitivity="sensitive", source_code="example"),
            "dim_x": TablesMeta(name="dim_x", columns_json=[], sensitivity="internal", source_code=None),
        },
        data_source_codes={"example": True},
        tokens=[
            Token(id=7, token_hash="th7", user_label="alice", status="active"),
            Token(id=8, token_hash="th8", user_label="bob", status="active"),
            Token(id=9, token_hash="th9", user_label="gone", status="revoked"),
        ],
        grants=[
            TokenRolePack(token_id=7, role_pack_id=1),
            TokenRolePack(token_id=8, role_pack_id=2),
            TokenRolePack(token_id=9, role_pack_id=2),
        ],
        data_apps=[DataApp(id=70, code="bi", name="BI", status="active")],
        # 网关授权行：fin 全开，ops 禁一列（与 manifest 快照一致）
        table_acls=[
            TableAcl(role_pack_id=1, table_name="ads_pay", allowed_columns=[], row_filter_sql=None),
            TableAcl(role_pack_id=2, table_name="ads_pay", allowed_columns=["!phone"], row_filter_sql=None),
        ],
        app_tables=[DataAppTableAcl(app_id=70, table_name="dim_x", allowed_columns=[], row_filter_sql=None)],
        app_templates=[DataAppTemplate(app_id=70, template_code="sql_daily")],
        usage=GraphUsage(
            user_role={("th7", "fin"): 5},
            user_template={("th7", "sql_daily"): 3},
            user_table={("th7", "ads_pay"): 4},
            app_calls={70: 9},
            app_table={(70, "dim_x"): 9},
        ),
    )
    base.update(over)
    return GraphInputs(**base)


def _add_version(inp, rp_idx, vid, ver, status, **manifest):
    rp = inp.role_packs[rp_idx]
    inp.versions.append((RolePackVersion(id=vid, role_pack_id=rp.id, version=ver, status=status,
                                         manifest_json=_manifest(**manifest)), rp))


def _ids(g, kind=None):
    return {n["id"] for n in g["nodes"] if kind is None or n["kind"] == kind}


def _edge(g, type_, s, t):
    return next((e for e in g["edges"] if (e["type"], e["source"], e["target"]) == (type_, s, t)), None)


def _issues(g, code):
    return {i["node_id"] for i in g["issues"] if i["code"] == code}


def test_nodes_cover_all_kinds_and_skip_revoked_users():
    g = build_graph(_inputs())
    assert _ids(g, "user") == {"user:7", "user:8"}
    assert _ids(g, "data_source") == {"data_source:example", "data_source:local"}
    assert "data_app:bi" in _ids(g)
    assert "workflow:wf_diag" in _ids(g)


def test_includes_follow_active_versions_only_by_default():
    g = build_graph(_inputs())
    assert _edge(g, "includes", "role_pack:ops", "metric:ret") is not None
    assert _edge(g, "includes", "role_pack:ops", "metric:unused") is None
    shared = _edge(g, "includes", "role_pack:fin", "metric:gmv")
    assert shared["basis"] == ["released"]
    gmv = next(n for n in g["nodes"] if n["id"] == "metric:gmv")
    assert gmv["metrics"]["ref_count"] == 2


def test_include_draft_adds_newest_draft_marked_draft_only():
    g = build_graph(_inputs(), include_draft=True)
    e = _edge(g, "includes", "role_pack:ops", "metric:unused")
    assert e["draft_only"] is True
    # 草稿边不算生效引用：unused 仍是孤儿
    assert "metric:unused" in _issues(g, "orphan")


def test_old_draft_behind_released_is_not_latest_draft():
    inp = _inputs()
    _add_version(inp, 0, 50, "v0", "draft", metric_codes=["unused"])
    g = build_graph(inp, include_draft=True)
    assert _edge(g, "includes", "role_pack:fin", "metric:unused") is None


def test_pinned_version_counts_as_active():
    inp = _inputs()
    _add_version(inp, 0, 90, "v0", "draft", metric_codes=["unused"])
    inp.pinned_set = {(1, "v0")}
    g = build_graph(inp)
    assert _edge(g, "includes", "role_pack:fin", "metric:unused")["basis"] == ["pinned"]


def test_governance_issues():
    g = build_graph(_inputs())
    assert "metric:unused" in _issues(g, "orphan")
    # 全局提示词靠 compose 拼接生效，不算孤儿
    assert f"system_prompt:{GLOBAL_SYSTEM_PROMPT_CODE}" not in _issues(g, "orphan")
    # dim_x 只被数据应用引用，也不算孤儿
    assert "table:dim_x" not in _issues(g, "orphan")
    assert "metric:old" in _issues(g, "archived_in_use")
    assert "metric:ret" in _issues(g, "stale")
    # fin 对 ads_pay 全列全行放开 → 敏感表告警
    assert "table:ads_pay" in _issues(g, "sensitive_unrestricted")
    # ops 有人授权但窗口内没人调用
    assert "role_pack:ops" in _issues(g, "idle_role")
    assert _edge(g, "grants", "user:8", "role_pack:ops")["idle"] is True
    assert "workflow:wf_diag" in _issues(g, "dangling_mention")


def test_workflow_contract_and_mentions():
    g = build_graph(_inputs())
    assert _edge(g, "depends_on", "workflow:wf_diag", "method:mth_attr") is not None
    assert _edge(g, "mentions", "workflow:wf_diag", "metric:gmv") is not None
    assert _edge(g, "mentions", "workflow:wf_diag", "sql_template:sql_daily") is not None
    # contract 已有结构化引用的不再重复画提及边
    assert _edge(g, "mentions", "workflow:wf_diag", "method:mth_attr") is None
    issue = next(i for i in g["issues"] if i["code"] == "dangling_mention")
    assert issue["refs"] == ["mq_ghost"]


def test_contract_ref_to_missing_asset_is_dangling_ref():
    inp = _inputs()
    inp.assets["workflow"]["wf_diag"].contract = {"depends_on_metrics": ["mq_nope"]}
    g = build_graph(inp)
    assert "workflow:wf_diag" in _issues(g, "dangling_ref")


def test_usage_weights_and_data_layer():
    g = build_graph(_inputs())
    assert _edge(g, "grants", "user:7", "role_pack:fin")["calls"] == 5
    assert _edge(g, "uses", "user:7", "table:ads_pay")["calls"] == 4
    assert _edge(g, "stored_in", "table:ads_pay", "data_source:example") is not None
    assert _edge(g, "stored_in", "table:dim_x", "data_source:local") is not None
    assert _edge(g, "app_uses", "data_app:bi", "table:dim_x")["calls"] == 9
    fin = next(n for n in g["nodes"] if n["id"] == "role_pack:fin")
    assert fin["metrics"] == {"calls": 5, "grant_count": 1, "active_users": 1}


def test_missing_source_and_deleted_asset_placeholders():
    inp = _inputs()
    inp.tables["dim_x"].source_code = "gone_src"
    inp.versions[0][0].manifest_json["metric_codes"].append("vanished")
    g = build_graph(inp)
    assert "data_source:gone_src" in _issues(g, "missing_source")
    assert "metric:vanished" in _issues(g, "missing_asset")


def test_scoped_operator_sees_only_own_subgraph():
    g = build_graph(_inputs(), scope_role_pack_id=2)
    ids = _ids(g)
    assert "role_pack:fin" not in ids
    assert "user:7" not in ids and "user:8" in ids
    assert "data_app:bi" not in ids
    assert {"metric:gmv", "metric:ret", "table:ads_pay", "data_source:example"} <= ids
    gmv = next(n for n in g["nodes"] if n["id"] == "metric:gmv")
    assert gmv["other_role_count"] == 1
    assert all(i["node_id"] in ids for i in g["issues"])
    assert all(e["source"] in ids and e["target"] in ids for e in g["edges"])
    assert g["meta"]["scoped"] is True


def test_scoped_to_missing_role_pack_returns_empty():
    g = build_graph(_inputs(), scope_role_pack_id=999)
    assert g["nodes"] == [] and g["edges"] == []


def test_table_acl_follows_gateway_rows_not_manifest_snapshot():
    inp = _inputs()
    # 存草稿把 fin 的授权改成禁列：manifest 快照仍是全开，但网关已按新授权执行
    inp.table_acls[0].allowed_columns = ["!phone"]
    g = build_graph(inp)
    e = _edge(g, "includes", "role_pack:fin", "table:ads_pay")
    assert e["acl"]["denied_columns"] == ["phone"]
    assert "table:ads_pay" not in _issues(g, "sensitive_unrestricted")


def test_open_gateway_grant_flags_sensitive_even_if_manifest_restricted():
    inp = _inputs()
    inp.table_acls[0].allowed_columns = ["!phone"]
    inp.table_acls[1].allowed_columns = []  # ops 的 manifest 快照禁列，网关实际全开
    g = build_graph(inp)
    assert _edge(g, "includes", "role_pack:ops", "table:ads_pay")["acl"]["denied_columns"] == []
    assert "table:ads_pay" in _issues(g, "sensitive_unrestricted")


def test_manifest_table_without_gateway_row_is_ungranted():
    inp = _inputs()
    inp.table_acls = inp.table_acls[1:]
    g = build_graph(inp)
    assert _edge(g, "includes", "role_pack:fin", "table:ads_pay")["acl"]["ungranted"] is True


def test_scoped_stale_issue_hides_other_role_packs():
    inp = _inputs()
    # fin 也引用 ret 且快照过时：全局视角两包都列出
    fin_v = inp.versions[0][0].manifest_json
    fin_v["metric_codes"].append("ret")
    fin_v["asset_hashes"]["metric"]["ret"] = "old"
    g = build_graph(inp)
    stale = next(i for i in g["issues"] if i["code"] == "stale" and i["node_id"] == "metric:ret")
    assert len(stale["versions"]) == 2
    for scope, own, other in ((1, "财务@v1", "运营"), (2, "运营@v2", "财务")):
        g = build_graph(inp, scope_role_pack_id=scope)
        stale = next(i for i in g["issues"] if i["code"] == "stale" and i["node_id"] == "metric:ret")
        assert stale["versions"] == [own]
        assert other not in str(g["issues"])


def test_scoped_drops_stale_issue_owned_only_by_other_pack():
    g = build_graph(_inputs(), scope_role_pack_id=1)
    # ret 只被 ops 引用且不在 fin 子图；gmv 共享但不过时
    assert not _issues(g, "stale")
    assert all("stale" not in n["issues"] for n in g["nodes"])


def test_contract_ref_to_deleted_placeholder_is_dangling_but_keeps_edge():
    inp = _inputs()
    inp.versions[0][0].manifest_json["metric_codes"].append("mq_vanished")
    inp.assets["workflow"]["wf_diag"].contract = {"depends_on_metrics": ["mq_vanished"]}
    g = build_graph(inp)
    assert "workflow:wf_diag" in _issues(g, "dangling_ref")
    assert _edge(g, "depends_on", "workflow:wf_diag", "metric:mq_vanished") is not None


def test_platform_terms_are_not_dangling_mentions():
    inp = _inputs()
    inp.assets["workflow"]["wf_diag"].workflow_md = "用 sql_template 工具，参见 sql_guard；口径前缀 mq_ecom_"
    g = build_graph(inp)
    assert "workflow:wf_diag" not in _issues(g, "dangling_mention")


def test_expired_tokens_are_not_users():
    from datetime import datetime

    inp = _inputs(now=datetime(2026, 10, 14))
    inp.tokens[0].expires_at = datetime(2026, 9, 1)
    inp.tokens[1].expires_at = datetime(2026, 12, 1)
    g = build_graph(inp)
    assert _ids(g, "user") == {"user:8"}


def test_disabled_source_marks_tables_disabled_and_flags_in_use():
    inp = _inputs(data_source_codes={"example": False})
    inp.tables["orphan_t"] = TablesMeta(name="orphan_t", columns_json=[], sensitivity="internal", source_code="example")
    g = build_graph(inp)
    status = {n["id"]: n["status"] for n in g["nodes"]}
    assert status["data_source:example"] == "disabled"
    assert status["table:ads_pay"] == "disabled"
    assert status["table:dim_x"] == "active"  # 本地表不受影响
    # 仍被引用 → 报错（前端据此保留显示）；没人引用 → 无问题、也不算孤儿（前端直接不展示）
    issue = next(i for i in g["issues"] if i["code"] == "archived_in_use" and i["node_id"] == "table:ads_pay")
    assert "所属数据源已停用" in issue["message"]
    assert "table:orphan_t" not in _issues(g, "archived_in_use")
    assert "table:orphan_t" not in _issues(g, "orphan")


def test_archived_table_marked_archived_and_flags_in_use():
    """表自身下线：status=archived（前端默认不展示）；仍被生效版本引用时报 archived_in_use。"""
    inp = _inputs()
    inp.tables["ads_pay"].enabled = False
    inp.tables["dim_x"].enabled = False
    g = build_graph(inp)
    status = {n["id"]: n["status"] for n in g["nodes"]}
    assert status["table:ads_pay"] == "archived"
    issue = next(i for i in g["issues"] if i["code"] == "archived_in_use" and i["node_id"] == "table:ads_pay")
    assert "已下线" in issue["message"]
    # 没人引用的下线表：不报孤儿
    if "table:dim_x" in status:
        assert status["table:dim_x"] == "archived"
        assert "table:dim_x" not in _issues(g, "orphan")


def test_archived_table_wins_over_disabled_source():
    inp = _inputs(data_source_codes={"example": False})
    inp.tables["ads_pay"].enabled = False
    g = build_graph(inp)
    status = {n["id"]: n["status"] for n in g["nodes"]}
    issue = next(i for i in g["issues"] if i["code"] == "archived_in_use" and i["node_id"] == "table:ads_pay")
    assert status["table:ads_pay"] == "archived"
    assert "已下线" in issue["message"]
