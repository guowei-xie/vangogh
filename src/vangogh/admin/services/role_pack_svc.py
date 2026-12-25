"""角色包编排：拼装 manifest_json 并写入 role_pack_versions。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.schemas import ComposeVersionReq
from vangogh.admin.services.impact_svc import manifest_asset_codes
from vangogh.common.contract_refs import refs_not_in_pack
from vangogh.common.errors import VangoghError
from vangogh.common.hashing import canonical_json, sha256_tagged
from vangogh.common.models import (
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
from vangogh.common.sql_guard import parse_denied_columns
from vangogh.gateway.query_service import column_names


def _checksum(manifest: dict[str, Any]) -> str:
    return sha256_tagged(canonical_json(manifest))


async def require_role_pack(session: AsyncSession, code: str) -> RolePack:
    """按 code 载入角色包，不存在则 404。跨服务共享的标准载入口。"""
    rp = (
        await session.execute(select(RolePack).where(RolePack.code == code))
    ).scalar_one_or_none()
    if rp is None:
        raise VangoghError("ROLE_PACK_NOT_FOUND", f"角色包 {code} 不存在", 404)
    return rp


GLOBAL_SYSTEM_PROMPT_CODE = "__platform_global__system_prompt"
"""平台全局 system_prompt 资产固定 code；compose 时若该资产存在且 enabled，
其 content 会被 prepend 到角色 system_prompt 之前，作为跨角色统一约束的承载。
不存在或 disabled 时透传角色原内容，向后兼容。
"""

# 角色包 code → system_prompt 资产 code 的派生规则（一对一硬绑定）。
# routes/role_packs.py（创建时派生）与 scope_svc（影响域反推角色包）共用。
SYSTEM_PROMPT_CODE_SUFFIX = "__system_prompt"


_ASSET_TYPE_LABEL = {
    "MetricDef": "metric",
    "MethodDef": "method",
    "SqlTemplate": "sql_template",
    "SystemPromptDef": "system_prompt",
    "WorkflowDef": "workflow",
}


def _format_method_example_block(me: MethodDef) -> str:
    """方法脚本走 role-pack 文件分发：bootstrap 时落到 `methods/<code>.py.tpl`，
    由本地 invoker（`methods/run.py`）注入 params 字典后执行。

    methods.md **不再嵌入代码块**，避免双重分发误导 LLM 自己重写参数化。
    没有 script_example 的 method 该函数返回空串（方法保留 prose 描述即可）。
    """
    example = (me.script_example or "").strip()
    if not example:
        return ""
    deps = (me.script_recommended_deps or "").strip()
    deps_hint = f"（推荐依赖：{deps}）" if deps else ""
    return (
        f"**可执行脚本**{deps_hint}：调用 "
        f"`python3 methods/run.py {me.code} '<params_json>'`；"
        f"参数 schema 见 `methods/{me.code}.json`。"
        "**不要手写参数化、不要重新生成代码。**\n\n"
    )


async def _load_enabled(session: AsyncSession, model, codes: list[str]) -> list:
    """按 code 列表批量加载 enabled=True 的资产，有任意缺失/停用立即 404/422。

    提前失败：compose_version 是原子操作，任一资产缺失或停用就拒绝整个版本组合。
    错误 details 暴露 missing_codes / disabled_codes / asset_type，便于前端定位修复。
    """
    if not codes:
        return []
    rows = (
        await session.execute(select(model).where(model.code.in_(codes)))
    ).scalars().all()
    asset_type = _ASSET_TYPE_LABEL.get(model.__name__, model.__name__)
    by_code = {r.code: r for r in rows}
    miss = sorted(set(codes) - by_code.keys())
    if miss:
        raise VangoghError(
            "ASSET_NOT_FOUND",
            f"{asset_type} 不存在: {miss}",
            404,
            {"asset_type": asset_type, "missing_codes": miss},
        )
    _raise_if_disabled(asset_type, by_code)
    return [by_code[c] for c in codes]


def _raise_if_disabled(asset_type: str, rows_by_key: dict[str, Any]) -> None:
    """compose 原子性：任一引用项已停用（表为已下线）就拒绝整个版本组合。"""
    disabled = sorted(k for k, r in rows_by_key.items() if not r.enabled)
    if disabled:
        raise VangoghError(
            "ASSET_DISABLED",
            f"{asset_type} 已停用，无法被新版本引用: {disabled}",
            422,
            {"asset_type": asset_type, "disabled_codes": disabled},
        )


async def raise_if_tables_archived(session: AsyncSession, names: list[str]) -> None:
    """授权里引用了已下线的表就拒绝（422 ASSET_DISABLED，与 compose 同口径）。

    compose 之外的授权写入口共用：发布既有版本（草稿可能早于表下线）、数据应用 ACL 替换。
    """
    if not names:
        return
    archived = (
        await session.execute(
            select(TablesMeta).where(
                TablesMeta.name.in_(names), TablesMeta.enabled.is_(False)
            )
        )
    ).scalars().all()
    _raise_if_disabled("table", {r.name: r for r in archived})


async def _load_global_system_prompt(
    session: AsyncSession,
) -> SystemPromptDef | None:
    """加载平台全局 system_prompt（GLOBAL_SYSTEM_PROMPT_CODE）。

    不存在或 disabled 一律返回 None；调用方按"无全局段"语义透传角色 system_prompt。
    """
    return (
        await session.execute(
            select(SystemPromptDef).where(
                SystemPromptDef.code == GLOBAL_SYSTEM_PROMPT_CODE,
                SystemPromptDef.enabled.is_(True),
            )
        )
    ).scalar_one_or_none()


def _compose_system_prompt(role_content: str, global_content: str | None) -> str:
    """全局段非空时 prepend 到角色段前，用三横分隔；否则透传角色段。"""
    if global_content and global_content.strip():
        return global_content.rstrip() + "\n\n---\n\n" + role_content
    return role_content


def _assert_acl_leaves_columns(
    table_name: str, real_cols: set[str], denied: set[str]
) -> None:
    """禁列不得覆盖一张表的全部列。

    网关的受限表重写会把受限表展开成裁掉禁列后的列清单（DuckDB 方言源用 ``* EXCLUDE``），排掉所有列时引擎报
    ``SELECT list is empty``——该角色对这张表的任何查询都会失败，且错误信息与权限
    毫无关系，排查起来会很久。这种配置的真实意图是"不授权这张表"，在 compose 期
    直接拦下并把话说明白。
    """
    if real_cols and real_cols <= denied:
        raise VangoghError(
            "TABLE_ACL_EXCLUDES_ALL_COLUMNS",
            f"表 {table_name} 的禁列覆盖了它的全部 {len(real_cols)} 个列，"
            "这会让该角色查这张表必然失败。若本意是不给该表权限，请把这条 table_acl 整条删掉",
            422,
        )


async def _build_references(
    session: AsyncSession,
    req: ComposeVersionReq,
    *,
    metrics: list[MetricDef],
    methods: list[MethodDef],
) -> dict[str, str]:
    """根据已加载的 metric / method + table_acl 拼装三件套。"""
    tbl_names = [e.table_name for e in req.table_acl]
    tbl_rows = (
        await session.execute(
            select(TablesMeta).where(TablesMeta.name.in_(tbl_names))
        )
    ).scalars().all()
    tbl_map = {r.name: r for r in tbl_rows}
    _raise_if_disabled("table", tbl_map)

    metrics_md = "# 指标口径\n\n"
    for m in metrics:
        metrics_md += f"## {m.name}（{m.code} · 单位：{m.unit or '-'}）\n\n"
        desc = (m.description or "").strip()
        if desc:
            metrics_md += f"{desc}\n\n"
        metrics_md += f"{m.definition}\n\n"
        if m.drilldown_dims:
            metrics_md += f"可下钻维度：{' · '.join(m.drilldown_dims)}\n\n"

    methods_md = "# 分析方法\n\n"
    for me in methods:
        methods_md += f"## {me.name}（{me.code}）\n\n{me.description}\n\n"
        methods_md += _format_method_example_block(me)

    tables_md = "# 可见数据表\n\n"
    acl_map = {e.table_name: e for e in req.table_acl}
    for tn in tbl_names:
        meta = tbl_map.get(tn)
        entry = acl_map[tn]
        cn_desc = meta.description if meta else ""
        tables_md += f"## {tn}\n\n"
        if cn_desc:
            tables_md += f"{cn_desc}\n\n"
        tables_md += "| 字段 | 类型 | 中文名 | 口径 |\n|---|---|---|---|\n"
        cols = (meta.columns_json if meta else []) or []
        # 黑名单语义：默认列出全部列，仅跳过被 "!col" 显式禁查的列
        denied = parse_denied_columns(entry.allowed_columns)
        _assert_acl_leaves_columns(tn, column_names(meta) if meta else set(), denied)
        for c in cols:
            if c.get("name") not in denied:
                tables_md += (
                    f"| {c.get('name', '')} | {c.get('type', '')} | "
                    f"{c.get('cn_name', '')} | {c.get('semantic', '')} |\n"
                )
        tables_md += "\n"

    return {
        "tables_md": tables_md,
        "metrics_md": metrics_md,
        "methods_md": methods_md,
    }


async def _build_manifest(
    session: AsyncSession, role: RolePack, req: ComposeVersionReq
) -> dict[str, Any]:
    """加载资产 + 拼装 manifest（compose / save_draft 共用）。"""
    metrics = await _load_enabled(session, MetricDef, req.metric_codes)
    methods = await _load_enabled(session, MethodDef, req.method_codes)
    sql_tpls = await _load_enabled(session, SqlTemplate, req.sql_template_codes)
    [system_prompt] = await _load_enabled(
        session, SystemPromptDef, [req.system_prompt_code]
    )
    workflows = await _load_enabled(
        session, WorkflowDef, req.workflow_codes
    )
    global_sp = await _load_global_system_prompt(session)
    refs = await _build_references(session, req, metrics=metrics, methods=methods)

    manifest: dict[str, Any] = {
        "role": role.code,
        "name": role.name,
        "description": role.description or "",
        "version": req.version,
        # 消费方仍 zero-join 拿到提示词与模板正文，但来源从 raw 字段改为资产派生。
        # 全局段（GLOBAL_SYSTEM_PROMPT_CODE）存在时 prepend，承载跨角色统一约束。
        "system_prompt": _compose_system_prompt(
            system_prompt.content,
            global_sp.content if global_sp else None,
        ),
        "system_prompt_code": system_prompt.code,
        "references": refs,
        "sql_templates": [
            {
                "id": s.code,
                "name": s.name,
                "sql": s.sql,
                "params": s.params_schema or [],
                "description": s.description or "",
            }
            for s in sql_tpls
        ],
        # 仅含带 script_example 的方法；纯 prose 方法只在 references.methods_md。
        "methods": [
            {
                "id": m.code,
                "name": m.name,
                "script": m.script_example,
                "params_schema": m.params_schema or [],
                "recommended_deps": m.script_recommended_deps or "",
                "description": m.description or "",
            }
            for m in methods
            if (m.script_example or "").strip()
        ],
        "workflows": [
            {
                "id": w.code,
                "name": w.name,
                "workflow_md": w.workflow_md,
                "contract": w.contract or {},
                "description": w.description or "",
            }
            for w in workflows
        ],
        # 原始入参保留进 manifest，让编辑器可以无损 round-trip。
        "metric_codes": list(req.metric_codes),
        "method_codes": list(req.method_codes),
        "workflow_codes": list(req.workflow_codes),
        "table_acl": [e.model_dump() for e in req.table_acl],
        # content_hash 快照：用于过时检测。
        "asset_hashes": {
            "metric": {m.code: m.content_hash for m in metrics},
            "method": {m.code: m.content_hash for m in methods},
            "sql_template": {s.code: s.content_hash for s in sql_tpls},
            "system_prompt": (
                {system_prompt.code: system_prompt.content_hash}
                | ({global_sp.code: global_sp.content_hash} if global_sp else {})
            ),
            "workflow": {w.code: w.content_hash for w in workflows},
        },
    }
    cs = _checksum(manifest)
    manifest["checksum"] = cs
    return manifest


def _compose_warnings(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """包内一致性弱校验：工作流 contract 声明依赖的方法 / 指标没一起入包。不拦截、不进 manifest。"""
    pack_codes = {kind: set(manifest_asset_codes(manifest, kind)) for kind in ("method", "metric")}
    return [
        w
        for wf in manifest.get("workflows") or []
        for w in refs_not_in_pack(wf["id"], wf.get("contract"), pack_codes)
    ]


async def _replace_table_acl(
    session: AsyncSession, role: RolePack, req: ComposeVersionReq
) -> None:
    """table_acl 替换式写入：旧条目不累积，每次 compose/save_draft 以本次 ACL 为准。"""
    old = (
        await session.execute(
            select(TableAcl).where(TableAcl.role_pack_id == role.id)
        )
    ).scalars().all()
    for r in old:
        await session.delete(r)
    for e in req.table_acl:
        session.add(
            TableAcl(
                role_pack_id=role.id,
                table_name=e.table_name,
                allowed_columns=e.allowed_columns,
                row_filter_sql=e.row_filter_sql,
            )
        )


async def compose_version(
    session: AsyncSession,
    role_code: str,
    req: ComposeVersionReq,
    *,
    commit: bool = True,
) -> dict[str, Any]:
    role = await _load_role(session, role_code)

    exists = (
        await session.execute(
            select(RolePackVersion).where(
                RolePackVersion.role_pack_id == role.id,
                RolePackVersion.version == req.version,
            )
        )
    ).scalar_one_or_none()
    if exists is not None:
        raise VangoghError(
            "VERSION_EXISTS", f"版本 {req.version} 已存在", 409
        )

    manifest = await _build_manifest(session, role, req)

    session.add(
        RolePackVersion(
            role_pack_id=role.id,
            version=req.version,
            manifest_json=manifest,
            checksum=manifest["checksum"],
            status="draft",
            change_summary=req.change_summary,
        )
    )

    await _replace_table_acl(session, role, req)

    if commit:
        await session.commit()
    else:
        await session.flush()
    return {
        "role_pack_id": role.id,
        "version": req.version,
        "checksum": manifest["checksum"],
        "warnings": _compose_warnings(manifest),
    }


async def update_draft_version(
    session: AsyncSession,
    role_code: str,
    version: str,
    req: ComposeVersionReq,
) -> dict[str, Any]:
    """原地覆盖一个未发布、未被 pin 过的草稿版本。

    判定标准：`ever_released_at IS NULL`（首次 release / 首次 pin 都会写入它）。
    一旦该字段非空，版本已"被外部看见过"，编辑必须 fork 新版本。
    """
    role = await _load_role(session, role_code)
    v = await _load_version_or_404(session, role.id, version)
    if v.ever_released_at is not None:
        raise VangoghError(
            "VERSION_NOT_EDITABLE",
            f"版本 {version} 已发布或被 pin 过，不能原地覆盖，请另存为新版本",
            409,
            {"ever_released_at": v.ever_released_at.isoformat()},
        )

    manifest = await _build_manifest(session, role, req)
    v.manifest_json = manifest
    v.checksum = manifest["checksum"]
    v.change_summary = req.change_summary
    await _replace_table_acl(session, role, req)

    await session.commit()
    return {
        "role_pack_id": role.id,
        "version": version,
        "checksum": manifest["checksum"],
        "warnings": _compose_warnings(manifest),
    }


async def release_version(
    session: AsyncSession, role_code: str, version: str
) -> dict[str, Any]:
    """将指定版本设为该 role_pack 当前"发布中"版本。

    语义：同一 role_pack 下至多一条 status=released。切换时把上一条 released
    自动回落为 draft，避免"多条 released 并存"导致的语义不唯一。目标版本若已
    是 released 则为幂等操作（仅刷新 released_at 与 current_version）。

    没有自动回滚：要切回历史版本，运营直接对那个版本再调用一次本接口即可。

    返回 {previous_released_version}：被自动回退为 draft 的旧 released 版本号；
    若本次为目标已是 released 的幂等操作或此前并无 released 版本，则为 None。
    前端用此信息在成功 toast 中向用户解释自动回退动作。
    """
    role = (
        await session.execute(select(RolePack).where(RolePack.code == role_code))
    ).scalar_one_or_none()
    if role is None:
        raise VangoghError("ROLE_PACK_NOT_FOUND", "角色包不存在", 404)
    target = (
        await session.execute(
            select(RolePackVersion).where(
                RolePackVersion.role_pack_id == role.id,
                RolePackVersion.version == version,
            )
        )
    ).scalar_one_or_none()
    if target is None:
        raise VangoghError("VERSION_NOT_FOUND", f"版本 {version} 不存在", 404)
    # 草稿可能早于表下线组好（下线前的引用检查只看生效版本），发布时再拦一次
    await raise_if_tables_archived(
        session, manifest_asset_codes(target.manifest_json or {}, "table_doc")
    )

    prev = (
        await session.execute(
            select(RolePackVersion.version)
            .where(RolePackVersion.role_pack_id == role.id)
            .where(RolePackVersion.status == "released")
            .where(RolePackVersion.id != target.id)
        )
    ).scalar_one_or_none()

    # 把同一 role_pack 下其他 released 版本回落为 draft（排除目标自己）
    await session.execute(
        update(RolePackVersion)
        .where(RolePackVersion.role_pack_id == role.id)
        .where(RolePackVersion.status == "released")
        .where(RolePackVersion.id != target.id)
        .values(status="draft")
    )

    now = datetime.now(UTC).replace(tzinfo=None)
    target.status = "released"
    target.released_at = now
    # ever_released_at 仅在首次发布时写入；后续重复 release 保留最早时间戳。
    if target.ever_released_at is None:
        target.ever_released_at = now
    role.current_version = version
    role.status = "active"
    await session.commit()
    return {"previous_released_version": prev}


async def unrelease_version(
    session: AsyncSession, role_code: str, version: str
) -> dict[str, Any]:
    """把已发布版本下线：version released → draft，role active → draft 并清空 current_version。

    pin 关系保留：token_role_pack 中指向该版本的 pin 不动；下次启动仍能解析到该版本
    （pin 解析与版本 status 无关）。运营如需归档角色包，可在下线后再走解绑 + 归档。
    """
    role = (
        await session.execute(select(RolePack).where(RolePack.code == role_code))
    ).scalar_one_or_none()
    if role is None:
        raise VangoghError("ROLE_PACK_NOT_FOUND", "角色包不存在", 404)
    target = (
        await session.execute(
            select(RolePackVersion).where(
                RolePackVersion.role_pack_id == role.id,
                RolePackVersion.version == version,
            )
        )
    ).scalar_one_or_none()
    if target is None:
        raise VangoghError("VERSION_NOT_FOUND", f"版本 {version} 不存在", 404)
    if target.status != "released":
        raise VangoghError(
            "VERSION_NOT_RELEASED",
            f"版本 {version} 当前状态 {target.status}，无需下线",
            409,
            {"status": target.status},
        )

    target.status = "draft"
    role.current_version = None
    role.status = "draft"
    await session.commit()
    return {"ok": True, "code": role.code, "version": version, "status": "draft"}


# ---------------- token pinning ----------------
async def _load_role(session: AsyncSession, role_code: str) -> RolePack:
    role = (
        await session.execute(select(RolePack).where(RolePack.code == role_code))
    ).scalar_one_or_none()
    if role is None:
        raise VangoghError("ROLE_PACK_NOT_FOUND", f"角色包 {role_code} 不存在", 404)
    return role


async def _load_version_or_404(
    session: AsyncSession, role_pack_id: int, version: str
) -> RolePackVersion:
    v = (
        await session.execute(
            select(RolePackVersion).where(
                RolePackVersion.role_pack_id == role_pack_id,
                RolePackVersion.version == version,
            )
        )
    ).scalar_one_or_none()
    if v is None:
        raise VangoghError("VERSION_NOT_FOUND", f"版本 {version} 不存在", 404)
    return v


async def replace_version_assignment(
    session: AsyncSession, role_code: str, version: str, token_ids: list[int]
) -> dict[str, int]:
    """全量替换该版本下的 pin 列表（PUT 语义，单事务）。

    - 仅影响该 (role_pack, version) 的 pin。
    - token_ids 必须均已 bind 该 role_pack；否则 TOKEN_NOT_BOUND。
    - 已绑定但本版本上未 pin 的：置为 version。
    - 已 pin 在本版本但不在 token_ids 中的：置 NULL。
    - 其它（pin 在其它版本上且不在 token_ids）保持不变。
    返回 {pinned, unpinned, unchanged}。
    """
    role = await _load_role(session, role_code)
    version_row = await _load_version_or_404(session, role.id, version)
    target = set(token_ids)

    bindings = (
        await session.execute(
            select(TokenRolePack).where(TokenRolePack.role_pack_id == role.id)
        )
    ).scalars().all()
    bound_ids = {b.token_id for b in bindings}
    missing = target - bound_ids
    if missing:
        raise VangoghError(
            "TOKEN_NOT_BOUND",
            f"以下 token 未绑定该角色包: {sorted(missing)}",
            400,
        )

    pinned = unpinned = unchanged = 0
    for b in bindings:
        if b.token_id in target:
            if b.pinned_version == version:
                unchanged += 1
            else:
                b.pinned_version = version
                pinned += 1
        else:
            if b.pinned_version == version:
                b.pinned_version = None
                unpinned += 1

    # 首次被任何 token pin 也视为"已发布过"——后续编辑保存必须 fork 新版本。
    if pinned > 0 and version_row.ever_released_at is None:
        version_row.ever_released_at = datetime.now(UTC).replace(tzinfo=None)

    await session.commit()
    return {"pinned": pinned, "unpinned": unpinned, "unchanged": unchanged}


async def patch_role_pack_meta(
    session: AsyncSession,
    role_code: str,
    *,
    name: str | None,
    description: str | None,
    commit: bool = True,
) -> dict[str, Any]:
    """改 role_packs 表的 name / description 元数据。

    None=不动；description 传 "" 可清空。两个字段都为 None → 422。
    commit=False 时由调用方负责事务收口（apply_proposal 路径用）。

    description 是路由摘要文案，对客户端的差异探针（读 list_role_packs）立即可见；
    但要让客户端缓存的 manifest_json["description"] 也更新，仍需 compose 新版本并 release。"""
    if name is None and description is None:
        raise VangoghError(
            "ROLE_PACK_PATCH_EMPTY",
            "name / description 至少需要提供一个字段",
            422,
        )
    role = await _load_role(session, role_code)
    if name is not None:
        role.name = name
    if description is not None:
        role.description = description
    if commit:
        await session.commit()
    # commit=False 路径不显式 flush：apply_proposal 末尾的 session.commit()
    # 会自动 flush 整个事务，跨越本 mutation + AuditLog 追加。
    return {
        "ok": True,
        "code": role.code,
        "name": role.name,
        "description": role.description or "",
    }


async def archive_role_pack(
    session: AsyncSession, role_code: str, confirmation_code: str
) -> dict[str, Any]:
    """软删除：把 RolePack 状态置为 archived；行数据/历史/ACL/反馈/审计均保留。"""
    if confirmation_code != role_code:
        raise VangoghError(
            "CONFIRMATION_MISMATCH",
            "确认 code 与角色包 code 不一致，删除已取消",
            400,
            {"expected_code": role_code},
        )

    role = await _load_role(session, role_code)

    if role.status == "archived":
        raise VangoghError(
            "ROLE_PACK_ALREADY_ARCHIVED",
            f"角色包 {role_code} 已是 archived 状态",
            409,
        )
    if role.status == "active":
        raise VangoghError(
            "ROLE_PACK_ACTIVE",
            "角色包仍处于 active，无法删除；请先把状态降到 draft（回退或归档当前发布版本）",
            422,
            {"status": role.status},
        )

    released = (
        await session.execute(
            select(RolePackVersion.version)
            .where(RolePackVersion.role_pack_id == role.id)
            .where(RolePackVersion.status == "released")
        )
    ).scalars().all()
    if released:
        raise VangoghError(
            "ROLE_PACK_HAS_RELEASED_VERSION",
            f"存在已发布版本，无法删除：{list(released)}",
            422,
            {"released_versions": list(released)},
        )

    # 绑定 token 可能很多，只取前 6 个做 UI 预览，配合 COUNT 给出精确总数。
    bound_total = (
        await session.execute(
            select(func.count())
            .select_from(TokenRolePack)
            .where(TokenRolePack.role_pack_id == role.id)
        )
    ).scalar_one()
    if bound_total:
        preview = (
            await session.execute(
                select(TokenRolePack.token_id)
                .where(TokenRolePack.role_pack_id == role.id)
                .limit(6)
            )
        ).scalars().all()
        raise VangoghError(
            "ROLE_PACK_HAS_BOUND_TOKENS",
            f"仍有 {bound_total} 个 token 绑定该角色包，请先解绑后再删除",
            422,
            {"bound_token_ids": list(preview), "bound_token_total": bound_total},
        )

    role.status = "archived"
    role.current_version = None
    await session.commit()
    return {"ok": True, "code": role.code, "status": role.status}


async def restore_role_pack(session: AsyncSession, role_code: str) -> dict[str, Any]:
    """归档恢复：archived → draft。不自动恢复版本发布状态，运营仍需重新走 release。"""
    role = await _load_role(session, role_code)
    if role.status != "archived":
        raise VangoghError(
            "ROLE_PACK_NOT_ARCHIVED",
            f"角色包 {role_code} 当前状态 {role.status}，无需恢复",
            409,
        )
    role.status = "draft"
    await session.commit()
    return {"ok": True, "code": role.code, "status": role.status}


async def list_bound_tokens(
    session: AsyncSession, role_code: str
) -> list[dict[str, Any]]:
    """列出该 role_pack 已绑定的所有 token，附带各自的 pinned_version（NULL 表示未 pin）。

    指派抽屉一次性拉所有候选 + 当前 pin 状态，避免前端跨多个接口拼装。
    """
    role = await _load_role(session, role_code)
    rows = (
        await session.execute(
            select(
                TokenRolePack.token_id,
                Token.user_label,
                Token.status,
                TokenRolePack.pinned_version,
            )
            .join(Token, Token.id == TokenRolePack.token_id)
            .where(TokenRolePack.role_pack_id == role.id)
            .order_by(Token.user_label)
        )
    ).all()
    return [
        {
            "token_id": tid,
            "user_label": label,
            "status": st,
            "pinned_version": pv,
        }
        for tid, label, st, pv in rows
    ]
