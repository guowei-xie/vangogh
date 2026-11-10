"""资产全景图：把散落在各处的软引用一次性组装成「节点 + 边 + 治理问题」。

全库没有外键，关系分别住在：
- 角色包版本 manifest_json（角色包 → 五类资产 / 表，含 table_acl 列行限制）；
- TokenRolePack（用户 → 角色包授权）；
- TablesMeta.source_code + config.ini（表 → 数据源）；
- DataAppTableAcl / DataAppTemplate（数据应用 → 表 / SQL 模板）；
- 工作流 contract 的 ``depends_on_*`` 标准键与 workflow_md 正文里直接写的 code；
- audit_log（窗口内「谁用了什么」，见 analytics.graph_usage）。

数据量小（版本数 × manifest code 数），整张图在内存里一次算完，前端本地筛选。

装配拆成 :func:`load_inputs`（查库）与 :func:`build_graph`（纯函数）两段，
后者不碰 DB，口径都能直接单测。「生效」判定沿用 impact_svc，保证图上的
引用关系与资产详情页「引用情况」同口径。
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.services import impact_svc
from vangogh.admin.services.analytics import ClientScope, DataAppScope
from vangogh.admin.services.analytics.graph_usage import GraphUsage, load_graph_usage
from vangogh.admin.services.role_pack_svc import GLOBAL_SYSTEM_PROMPT_CODE
from vangogh.common.auth import is_expired
from vangogh.common.contract_refs import CONTRACT_REF_KEYS, extract_refs
from vangogh.common.models import (
    DataApp,
    DataAppTableAcl,
    DataAppTemplate,
    RolePack,
    RolePackVersion,
    TableAcl,
    TablesMeta,
    Token,
    TokenRolePack,
)
from vangogh.common.sql_guard import parse_denied_columns
from vangogh.gateway.query_service import LOCAL_SOURCE, source_label

ASSET_KINDS = impact_svc.ALL_KINDS

# 正文提及：按已知 code 集合精确匹配；只有带这些前缀却查无此 code 的才算悬空，
# 免得把正文里的普通英文单词当成坏引用。
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,}")
_DANGLING_PREFIXES = ("mq_", "mth_", "sql_")
# 带前缀但不是资产 code 的平台术语（工具 / 字段名），正文里常见，不算悬空
_PLATFORM_TERMS = frozenset({
    "sql_template", "sql_templates", "sql_template_codes", "sql_guard",
    "sql_index", "sql_arg", "sql_examples",
})
_MENTION_KINDS = ("metric", "method", "sql_template", "workflow")


def node_id(kind: str, key: Any) -> str:
    return f"{kind}:{key}"


@dataclass
class GraphInputs:
    role_packs: list[RolePack]
    versions: list[tuple[RolePackVersion, RolePack]]
    pinned_set: set[tuple[int, str]]
    assets: dict[str, dict[str, Any]]  # kind -> {code: row}
    tables: dict[str, TablesMeta]
    data_source_codes: dict[str, bool]  # config 段 code -> enabled
    tokens: list[Token]
    grants: list[TokenRolePack]
    data_apps: list[DataApp]
    # 网关真正执行的角色包表授权（每包一份，随 compose / 存草稿整体替换），不是 manifest 快照
    table_acls: list[TableAcl]
    app_tables: list[DataAppTableAcl]
    app_templates: list[DataAppTemplate]
    usage: GraphUsage = field(default_factory=GraphUsage)
    # 判 token 过期的时刻；None = 当前（is_expired 内置 now_utc 基准），单测注入固定值
    now: datetime | None = None


async def load_inputs(
    session: AsyncSession,
    data_source_codes: dict[str, bool],
    usage: GraphUsage,
    *,
    include_draft: bool = False,
) -> GraphInputs:
    async def _all(model):
        return list((await session.execute(select(model))).scalars().all())

    role_packs = await _all(RolePack)
    pinned_set = await impact_svc.pinned_version_set(session)
    return GraphInputs(
        role_packs=role_packs,
        versions=await _load_candidate_versions(session, role_packs, pinned_set, include_draft),
        pinned_set=pinned_set,
        assets=await impact_svc.load_all_assets(session),
        tables={t.name: t for t in await _all(TablesMeta)},
        data_source_codes=data_source_codes,
        tokens=await _all(Token),
        grants=await _all(TokenRolePack),
        data_apps=await _all(DataApp),
        table_acls=await _all(TableAcl),
        app_tables=await _all(DataAppTableAcl),
        app_templates=await _all(DataAppTemplate),
        usage=usage,
    )


async def _load_candidate_versions(
    session: AsyncSession,
    role_packs: list[RolePack],
    pinned_set: set[tuple[int, str]],
    include_draft: bool,
) -> list[tuple[RolePackVersion, RolePack]]:
    """只取可能入图的版本：生效版本 + 每包最新一份草稿。

    manifest_json 内嵌整份提示词、SQL、正文，历史版本随 compose 只增不减；
    先只读轻量列挑出版本，再按 id 取 manifest，避免每次打开页面都拉全部历史。
    """
    light = (
        await session.execute(
            select(
                RolePackVersion.id, RolePackVersion.role_pack_id,
                RolePackVersion.version, RolePackVersion.status,
            )
        )
    ).all()
    wanted = [
        vid for vid, basis in _pick_versions(light, pinned_set).items()
        if include_draft or basis != "draft"
    ]
    if not wanted:
        return []
    packs = {rp.id: rp for rp in role_packs}
    rows = (
        await session.execute(select(RolePackVersion).where(RolePackVersion.id.in_(wanted)))
    ).scalars().all()
    return [(v, packs[v.role_pack_id]) for v in rows if v.role_pack_id in packs]


async def get_graph(
    session: AsyncSession,
    *,
    window_start: Any,
    window_end: Any,
    include_draft: bool,
    scope_role_pack_id: int | None,
    data_source_codes: dict[str, bool],
) -> dict[str, Any]:
    """路由入口：按权限范围取用量、装配并组图。

    绑定角色包的运营只看自己角色的子图：数据应用不在其中，只取 client 用量并按
    本角色收窄；绑定的角色包已不存在时子图为空（不能退化成「不按角色过滤」）。
    """
    role_code = None
    if scope_role_pack_id is not None:
        rp = await session.get(RolePack, scope_role_pack_id)
        if rp is None:
            return _graph_payload(_Builder(), include_draft=include_draft, scoped=True)
        role_code = rp.code
    client = ClientScope(
        start=window_start, end=window_end, granularity="day", role_code=role_code
    )
    data_app = (
        None if role_code else DataAppScope(start=window_start, end=window_end, granularity="day")
    )
    usage = await load_graph_usage(session, client, data_app)
    inputs = await load_inputs(session, data_source_codes, usage, include_draft=include_draft)
    return build_graph(inputs, include_draft=include_draft, scope_role_pack_id=scope_role_pack_id)


# ---------------------------------------------------------------- 组装


class _Builder:
    def __init__(self) -> None:
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.issues: list[dict[str, Any]] = []

    def node(self, kind: str, key: Any, label: str, **attrs: Any) -> str:
        nid = node_id(kind, key)
        if nid not in self.nodes:
            self.nodes[nid] = {
                "id": nid, "kind": kind, "key": str(key), "label": label,
                "status": "active", "metrics": {}, "issues": [], **attrs,
            }
        return nid

    def edge(self, type_: str, source: str, target: str, **attrs: Any) -> dict[str, Any]:
        key = (type_, source, target)
        e = self.edges.get(key)
        if e is None:
            e = self.edges[key] = {
                "id": f"{type_}|{source}|{target}", "type": type_,
                "source": source, "target": target, **attrs,
            }
        return e

    def issue(self, code: str, nid: str, severity: str, message: str, **detail: Any) -> None:
        self.issues.append(
            {"code": code, "node_id": nid, "severity": severity, "message": message, **detail}
        )
        node = self.nodes.get(nid)
        if node is not None and code not in node["issues"]:
            node["issues"].append(code)


def _acl_open(acl: dict[str, Any]) -> bool:
    """全列、全行可查：没有禁列也没有行过滤。"""
    return not acl.get("denied_columns") and not acl.get("row_filter")


def _acl_summary(row: TableAcl | DataAppTableAcl | None) -> dict[str, Any]:
    """表授权行 → 列 / 行限制摘要；列语义同网关（parse_denied_columns 黑名单）。

    ``row is None``：manifest 列了这张表，但网关授权表里没有这一行，实际查不了。
    """
    if row is None:
        return {"denied_columns": [], "row_filter": False, "ungranted": True}
    return {
        "denied_columns": sorted(parse_denied_columns(row.allowed_columns)),
        "row_filter": bool(row.row_filter_sql),
    }


def _pick_versions(rows: Iterable[Any], pinned_set: set[tuple[int, str]]) -> dict[int, str]:
    """入图版本的唯一判定：{version.id: 口径}，口径 ∈ released / pinned / draft。

    生效 = released 或被 active token pin（同 impact_svc）；草稿只取每包最新、且比
    该包所有生效版本都新的那一份——发布回落留下的旧草稿不算「最新草稿」。
    ``rows`` 只需带 id / role_pack_id / version / status，轻量行与 ORM 对象都行。
    """
    picked: dict[int, str] = {}
    newest_active: dict[int, int] = {}
    latest_draft: dict[int, int] = {}
    for r in rows:
        if impact_svc.is_version_active(r, r.role_pack_id, pinned_set):
            picked[r.id] = "released" if r.status == "released" else "pinned"
            newest_active[r.role_pack_id] = max(newest_active.get(r.role_pack_id, 0), r.id)
        elif r.status == "draft" and r.id > latest_draft.get(r.role_pack_id, 0):
            latest_draft[r.role_pack_id] = r.id
    for rp_id, vid in latest_draft.items():
        if vid > newest_active.get(rp_id, 0):
            picked[vid] = "draft"
    return picked


def _select_versions(
    inputs: GraphInputs, include_draft: bool
) -> list[tuple[RolePackVersion, RolePack, str]]:
    """返回 (version, role_pack, 口径)；不含草稿时去掉 draft 口径。"""
    picked = _pick_versions((v for v, _ in inputs.versions), inputs.pinned_set)
    return [
        (v, rp, picked[v.id])
        for v, rp in inputs.versions
        if v.id in picked and (include_draft or picked[v.id] != "draft")
    ]


def build_graph(
    inputs: GraphInputs,
    *,
    include_draft: bool = False,
    scope_role_pack_id: int | None = None,
) -> dict[str, Any]:
    b = _Builder()
    usage = inputs.usage

    # ---- 角色包
    live_packs = {rp.id: rp for rp in inputs.role_packs if rp.status != "archived"}
    for rp in live_packs.values():
        b.node(
            "role_pack", rp.code, rp.name,
            status=rp.status, db_id=rp.id, current_version=rp.current_version,
            description=rp.description,
        )

    # ---- 资产（含已归档：用于发现「归档仍被引用」）
    for kind in ASSET_KINDS:
        for code, row in inputs.assets.get(kind, {}).items():
            nid = b.node(
                kind, code, row.name or code,
                status="active" if row.enabled else "archived",
                db_id=row.id, description=getattr(row, "description", None),
                updated_at=getattr(row, "updated_at", None),
            )
            if kind == "system_prompt" and code == GLOBAL_SYSTEM_PROMPT_CODE:
                b.nodes[nid]["global"] = True

    # ---- 数据源 / 表
    for code, enabled in inputs.data_source_codes.items():
        b.node("data_source", code, code, status="active" if enabled else "disabled")
    b.node("data_source", LOCAL_SOURCE, "本地库", local=True)
    for name, t in inputs.tables.items():
        tid = b.node(
            "table", name, name,
            sensitivity=t.sensitivity, schema=t.schema_name, description=t.description,
            column_count=len(t.columns_json or []), source_code=t.source_code,
        )
        src = source_label(t.source_code)
        if not t.enabled:
            # 表自身下线：与资产归档同一口径（默认不展示，仍被引用时报 archived_in_use）
            b.nodes[tid]["status"] = "archived"
        elif inputs.data_source_codes.get(src) is False:
            # 数据源停用 ⇒ 表随之失效：默认不展示，仍被引用时由 archived_in_use 报出
            b.nodes[tid]["status"] = "disabled"
        sid = node_id("data_source", src)
        if sid not in b.nodes:
            b.node("data_source", src, src, status="missing")
            b.issue("missing_source", sid, "error", f"数据源 {src} 不在 config.ini 中，引用它的表查询会失败")
        b.edge("stored_in", tid, sid)

    # ---- 角色包 → 资产 / 表（manifest）
    includes_by_target: dict[str, set[str]] = defaultdict(set)  # 生效口径的引用方
    # target -> reason -> ["名称@版本"]；绑定运营视角只收本角色包的版本，他包名称不进问题明细
    stale_by_target: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    # 表限制按包取网关授权行，与版本无关：pin 旧版本的用户也走这同一份授权
    pack_acls = {(r.role_pack_id, r.table_name): r for r in inputs.table_acls}
    for v, rp, basis in _select_versions(inputs, include_draft):
        if rp.id not in live_packs:
            continue
        rid = node_id("role_pack", rp.code)
        manifest = v.manifest_json or {}
        stale = {
            (s["kind"], s["code"]): s["reason"]
            for s in impact_svc.stale_refs_for_manifest(manifest, inputs.assets)
        } if basis != "draft" else {}
        for kind in (*ASSET_KINDS, "table_doc"):
            graph_kind = "table" if kind == "table_doc" else kind
            for code in impact_svc.manifest_asset_codes(manifest, kind):
                tid = node_id(graph_kind, code)
                # manifest 引用了库里已删除的资产 / 未登记的表：占位节点承接这条边
                b.node(graph_kind, code, code, status="deleted")
                e = b.edge("includes", rid, tid, versions=[], basis=[])
                e["versions"].append(v.version)
                if basis not in e["basis"]:
                    e["basis"].append(basis)
                if kind == "table_doc":
                    e["acl"] = _acl_summary(pack_acls.get((rp.id, code)))
                if basis == "draft":
                    continue
                includes_by_target[tid].add(rid)
                reason = stale.get((kind, code))
                if reason:
                    e["stale"] = reason
                    # 停用 / 已删由 archived_in_use / missing_asset 表达，不重复报 stale
                    if reason not in ("disabled", "deleted") and scope_role_pack_id in (None, rp.id):
                        stale_by_target[tid][reason].append(f"{rp.name}@{v.version}")
    for e in b.edges.values():
        if e["type"] == "includes":
            e["draft_only"] = e["basis"] == ["draft"]

    # ---- 工作流 → 方法 / 指标（contract 标准键 + 正文提及）
    known: dict[str, str] = {}
    for kind in _MENTION_KINDS:
        for code in inputs.assets.get(kind, {}):
            known.setdefault(code, kind)
    for code, wf in inputs.assets.get("workflow", {}).items():
        wid = node_id("workflow", code)
        refs: set[str] = set()
        wf_refs = extract_refs(wf.contract)
        for key, kind in CONTRACT_REF_KEYS.items():
            for ref in wf_refs[kind]:
                tid = node_id(kind, ref)
                target = b.nodes.get(tid)
                if target is None or target.get("status") == "deleted":
                    # 已删资产可能因 manifest 引用留有占位节点：仍算悬空，但保留边供影响面追溯
                    b.issue("dangling_ref", wid, "error", f"contract.{key} 引用了不存在的 {ref}", ref=ref)
                if target is None:
                    continue
                b.edge("depends_on", wid, tid)
                refs.add(tid)
        dangling: list[str] = []
        for word in dict.fromkeys(_WORD_RE.findall(wf.workflow_md or "")):
            kind = known.get(word)
            if kind is None:
                if (
                    word.startswith(_DANGLING_PREFIXES)
                    and word not in _PLATFORM_TERMS
                    and not word.endswith("_")  # mq_ecom_ 这类前缀写法
                ):
                    dangling.append(word)
                continue
            tid = node_id(kind, word)
            if tid != wid and tid not in refs:
                b.edge("mentions", wid, tid)
        if dangling:
            b.issue(
                "dangling_mention", wid, "warn",
                f"正文提到 {len(dangling)} 个不存在的 code", refs=dangling,
            )

    # ---- 用户 → 角色包（授权 + 窗口内调用合成一条边）
    # 有效用户与鉴权同口径（common.auth.authenticate）：状态 active 且未过期
    token_by_hash = {
        t.token_hash: t for t in inputs.tokens
        if t.status == "active"
        and not is_expired(t.expires_at, inputs.now)
    }
    tokens_by_id = {t.id: t for t in token_by_hash.values()}
    user_calls = usage.user_calls()
    for t in tokens_by_id.values():
        uid = b.node(
            "user", t.id, t.user_label,
            last_used_at=t.last_used_at, db_id=t.id,
        )
        b.nodes[uid]["metrics"]["calls"] = user_calls.get(t.token_hash, 0)
    pack_by_code = {rp.code: rp for rp in live_packs.values()}
    for g in inputs.grants:
        t, rp = tokens_by_id.get(g.token_id), live_packs.get(g.role_pack_id)
        if t is None or rp is None:
            continue
        b.edge(
            "grants", node_id("user", t.id), node_id("role_pack", rp.code),
            granted=True, pinned_version=g.pinned_version,
            calls=usage.user_role.get((t.token_hash, rp.code), 0),
        )
    for (th, rc), n in usage.user_role.items():
        t, rp = token_by_hash.get(th), pack_by_code.get(rc)
        if t is None or rp is None:
            continue
        # 已授权的边在上面建过（calls 同源），这里只补「没授权却调用了」的
        b.edge(
            "grants", node_id("user", t.id), node_id("role_pack", rp.code),
            granted=False, calls=n,
        )
    for kind, counts in (("sql_template", usage.user_template), ("table", usage.user_table)):
        for (th, key), n in counts.items():
            t = token_by_hash.get(th)
            tid = node_id(kind, key)
            if t is not None and tid in b.nodes:
                b.edge("uses", node_id("user", t.id), tid, calls=n)

    # ---- 数据应用
    apps = {a.id: a for a in inputs.data_apps if a.status != "archived"}
    for a in apps.values():
        aid = b.node("data_app", a.code, a.name, status=a.status, db_id=a.id, description=a.description)
        b.nodes[aid]["metrics"]["calls"] = usage.app_calls.get(a.id, 0)
    for acl in inputs.app_tables:
        a = apps.get(acl.app_id)
        if a is None:
            continue
        tid = b.node("table", acl.table_name, acl.table_name, status="deleted")
        b.edge(
            "app_uses", node_id("data_app", a.code), tid,
            acl=_acl_summary(acl),
            calls=usage.app_table.get((a.id, acl.table_name), 0),
        )
    for tpl in inputs.app_templates:
        a = apps.get(tpl.app_id)
        if a is None:
            continue
        tid = b.node("sql_template", tpl.template_code, tpl.template_code, status="deleted")
        b.edge(
            "app_uses", node_id("data_app", a.code), tid,
            calls=usage.app_template.get((a.id, tpl.template_code), 0),
        )

    _fill_metrics(b, includes_by_target)
    # 敏感表的全开授权直接数网关授权行：存草稿也会替换授权行，草稿口径的表同样已可查
    open_grants: dict[str, int] = defaultdict(int)
    for r in inputs.table_acls:
        if r.role_pack_id in live_packs and _acl_open(_acl_summary(r)):
            open_grants[node_id("table", r.table_name)] += 1
    _detect_issues(b, includes_by_target, stale_by_target, open_grants)

    if scope_role_pack_id is not None:
        rp = live_packs.get(scope_role_pack_id)
        _trim_to_role_pack(b, node_id("role_pack", rp.code) if rp else None)

    return _graph_payload(b, include_draft=include_draft, scoped=scope_role_pack_id is not None)


def _graph_payload(b: _Builder, *, include_draft: bool, scoped: bool) -> dict[str, Any]:
    return {
        "nodes": list(b.nodes.values()),
        "edges": list(b.edges.values()),
        "issues": b.issues,
        "meta": {"include_draft": include_draft, "scoped": scoped},
    }


def _fill_metrics(b: _Builder, includes_by_target: dict[str, set[str]]) -> None:
    calls_in: dict[str, int] = defaultdict(int)
    grant_count: dict[str, int] = defaultdict(int)
    active_users: dict[str, int] = defaultdict(int)
    for e in b.edges.values():
        n = e.get("calls") or 0
        if e["type"] in ("grants", "uses", "app_uses"):
            calls_in[e["target"]] += n
        if e["type"] == "grants":
            if e.get("granted"):
                grant_count[e["target"]] += 1
            if n:
                active_users[e["target"]] += 1
    for nid, node in b.nodes.items():
        m = node["metrics"]
        kind = node["kind"]
        if kind == "role_pack":
            m.update(
                calls=calls_in.get(nid, 0),
                grant_count=grant_count.get(nid, 0),
                active_users=active_users.get(nid, 0),
            )
        elif kind in ASSET_KINDS or kind == "table":
            m["ref_count"] = len(includes_by_target.get(nid, ()))
            if kind in ("sql_template", "table"):
                m["calls"] = calls_in.get(nid, 0)


def _detect_issues(
    b: _Builder,
    includes_by_target: dict[str, set[str]],
    stale_by_target: dict[str, dict[str, list[str]]],
    open_refs: dict[str, int],
) -> None:
    """``open_refs``：table node_id → 角色包全开授权数；这里再叠加数据应用的全开授权。"""
    app_targets: set[str] = set()
    for e in b.edges.values():
        if e["type"] == "app_uses":
            app_targets.add(e["target"])
        if e["type"] == "grants" and e.get("granted") and not e.get("calls"):
            e["idle"] = True
        if e["type"] == "app_uses" and e.get("acl") and _acl_open(e["acl"]):
            open_refs[e["target"]] += 1
    for nid, node in b.nodes.items():
        kind, status = node["kind"], node["status"]
        referrers = includes_by_target.get(nid, set())
        if kind in ASSET_KINDS or kind == "table":
            if status == "deleted":
                b.issue("missing_asset", nid, "error", "被引用但库里已不存在")
            elif status in ("archived", "disabled") and referrers:
                what = (
                    "所属数据源已停用" if status == "disabled"
                    else "已下线" if kind == "table"
                    else "已归档"
                )
                b.issue(
                    "archived_in_use", nid, "error",
                    f"{what}，仍被 {len(referrers)} 个角色包的生效版本引用",
                )
            elif (
                status == "active"
                and not referrers
                and not node.get("global")
                and nid not in app_targets
            ):
                b.issue("orphan", nid, "info", "没有任何生效角色包或数据应用引用")
        for reason, where in stale_by_target.get(nid, {}).items():
            # 文案由前端按 reason 渲染（与角色包页同一份 staleLabel）
            b.issue(
                "stale", nid, "warn", f"{', '.join(where)} 需重新 compose",
                reason=reason, versions=where,
            )
        if kind == "table" and node.get("sensitivity") == "sensitive" and open_refs.get(nid):
            b.issue(
                "sensitive_unrestricted", nid, "warn",
                f"敏感表被 {open_refs[nid]} 处授权全列、全行可查",
            )
        m = node["metrics"]
        if kind == "role_pack" and m.get("grant_count") and not m.get("calls"):
            b.issue("idle_role", nid, "info", f"{m['grant_count']} 人已授权，窗口内无人使用")


def _trim_to_role_pack(b: _Builder, rid: str | None) -> None:
    """绑定角色包的运营只看自己角色的子图。

    保留：本角色包、授权/使用它的用户、它引用的资产与表、这些表的数据源，以及
    保留节点之间的边（如工作流 → 方法）。共享资产被其他角色引用的情况只以
    ``other_role_count`` 计数透出，不下发其他角色包节点。
    """
    if rid is None:
        b.nodes.clear()
        b.edges.clear()
        b.issues.clear()
        return
    keep = {rid}
    for e in b.edges.values():
        if e["type"] == "includes" and e["source"] == rid:
            keep.add(e["target"])
        elif e["type"] == "grants" and e["target"] == rid:
            keep.add(e["source"])
    for e in b.edges.values():
        if e["type"] == "stored_in" and e["source"] in keep:
            keep.add(e["target"])
    other_roles: dict[str, int] = defaultdict(int)
    for e in b.edges.values():
        if e["type"] == "includes" and e["source"] != rid and e["target"] in keep:
            other_roles[e["target"]] += 1
    b.nodes = {nid: n for nid, n in b.nodes.items() if nid in keep}
    for nid, n in other_roles.items():
        b.nodes[nid]["other_role_count"] = n
    b.edges = {
        k: e for k, e in b.edges.items()
        if e["source"] in keep and e["target"] in keep
        and not (e["type"] == "grants" and e["target"] != rid)
    }
    b.issues = [i for i in b.issues if i["node_id"] in keep]
