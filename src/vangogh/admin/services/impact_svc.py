"""角色包版本对内容资产的过时检测。

stale 判定：manifest.asset_hashes[kind][code] 与当前 asset.content_hash 不一致 / 资产已停用 / 资产已删 / 老 manifest 缺快照。

按用途分两路：
- 资产视角（list_asset_impact / list_referencing_versions）：只看「当前生效」的版本（released 或被 active token Pin），不带 stale 标记，资产页只用作中性的引用关系展示。
- 角色包视角（list_stale_refs_by_version）：包含全部版本（含 draft、被替代版本），按 version 聚合 stale 明细，角色包详情页据此提示「哪个版本需要重 compose」。
"""
from __future__ import annotations

from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.contract_refs import CONTRACT_REF_KEYS, extract_refs
from vangogh.common.models import (
    MethodDef,
    MetricDef,
    RolePack,
    RolePackVersion,
    SqlTemplate,
    SystemPromptDef,
    TablesMeta,
    Token,
    TokenRolePack,
    WorkflowDef,
)

AssetKind = Literal[
    "metric", "method", "sql_template", "system_prompt", "workflow"
]
# 引用反查还多覆盖表元数据：它没有 content_hash 快照（不进 stale 检测），
# 但「哪些角色包版本在用这张表」与其他资产同一口径。
ImpactKind = AssetKind | Literal["table_doc"]

_ASSET_MODELS = {
    "metric": MetricDef,
    "method": MethodDef,
    "sql_template": SqlTemplate,
    "system_prompt": SystemPromptDef,
    "workflow": WorkflowDef,
    "table_doc": TablesMeta,
}
# TablesMeta 的业务主键是 name，不是 code。
_ASSET_CODE_ATTR = {"table_doc": "name"}
ALL_KINDS: tuple[AssetKind, ...] = (
    "metric",
    "method",
    "sql_template",
    "system_prompt",
    "workflow",
)


def manifest_asset_codes(manifest: dict[str, Any], kind: str) -> list[str]:
    if kind == "metric":
        return list(manifest.get("metric_codes") or [])
    if kind == "method":
        return list(manifest.get("method_codes") or [])
    if kind == "system_prompt":
        code = manifest.get("system_prompt_code")
        return [code] if code else []
    if kind == "workflow":
        return list(manifest.get("workflow_codes") or [])
    # table_doc 只服务影响域反查（scope_svc）：表归属看 table_acl；
    # 不进 ALL_KINDS——表元数据没有 content_hash 快照，stale 检测不适用。
    if kind == "table_doc":
        return [
            e.get("table_name")
            for e in (manifest.get("table_acl") or [])
            if e.get("table_name")
        ]
    return [item.get("id") for item in (manifest.get("sql_templates") or []) if item.get("id")]


def _manifest_hash(manifest: dict[str, Any], kind: AssetKind, code: str) -> str | None:
    return ((manifest.get("asset_hashes") or {}).get(kind) or {}).get(code)


def _stale_reason(asset: Any, snapshot_hash: str | None) -> str | None:
    if asset is None:
        return "deleted"
    if not asset.enabled:
        return "disabled"
    if snapshot_hash is None:
        return "missing_snapshot"
    if asset.content_hash != snapshot_hash:
        return "content_changed"
    return None


async def _load_assets_by_kind(
    session: AsyncSession, kind: ImpactKind
) -> dict[str, Any]:
    model = _ASSET_MODELS[kind]
    code_attr = _ASSET_CODE_ATTR.get(kind, "code")
    rows = (await session.execute(select(model))).scalars().all()
    return {getattr(r, code_attr): r for r in rows}


async def load_all_assets(
    session: AsyncSession,
) -> dict[AssetKind, dict[str, Any]]:
    return {k: await _load_assets_by_kind(session, k) for k in ALL_KINDS}


def stale_refs_for_manifest(
    manifest: dict[str, Any], assets_by_kind: dict[AssetKind, dict[str, Any]]
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for kind in ALL_KINDS:
        for code in manifest_asset_codes(manifest, kind):
            reason = _stale_reason(
                assets_by_kind[kind].get(code), _manifest_hash(manifest, kind, code)
            )
            if reason:
                result.append({"kind": kind, "code": code, "reason": reason})
    return result


async def list_stale_refs_in_version(
    session: AsyncSession, version: RolePackVersion
) -> list[dict[str, Any]]:
    assets = await load_all_assets(session)
    return stale_refs_for_manifest(version.manifest_json or {}, assets)


async def iter_versions(
    session: AsyncSession,
) -> list[tuple[RolePackVersion, RolePack]]:
    return list(
        (
            await session.execute(
                select(RolePackVersion, RolePack)
                .join(RolePack, RolePack.id == RolePackVersion.role_pack_id)
            )
        ).all()
    )


def _iter_active_referencing(
    versions: list[tuple[RolePackVersion, RolePack]],
    pinned_set: set[tuple[int, str]],
    kind: str,
    code: str,
):
    """遍历「当前生效」（released 或被 active token Pin）且引用了 (kind, code) 的版本，
    yield (version, role_pack)。list_referencing_versions（按版本展开）与
    list_referencing_role_pack_ids（按角色包去重）共用同一套过滤。"""
    for v, rp in versions:
        if not is_version_active(v, rp.id, pinned_set):
            continue
        if code in manifest_asset_codes(v.manifest_json or {}, kind):
            yield v, rp


async def list_referencing_versions(
    session: AsyncSession, kind: ImpactKind, code: str
) -> list[dict[str, Any]]:
    """资产详情页：列出引用了 (kind, code) 的「当前生效」角色包版本（中性视图，无 stale 标记）。

    仅返回 ``status="released"`` 或被任意 active token Pin 的版本——已被替代的旧 draft、
    纯草稿、无人引用的历史版本不展示。过时判定不再在这里输出；运营要看 stale，
    去对应角色包详情页（包含 draft 在内的全版本视图）。
    """
    versions = await iter_versions(session)
    pinned_set = await pinned_version_set(session)
    return [
        {
            "role_pack_code": rp.code,
            "role_pack_name": rp.name,
            "version": v.version,
            "status": v.status,
        }
        for v, rp in _iter_active_referencing(versions, pinned_set, kind, code)
    ]


async def dependent_workflows_by_code(
    session: AsyncSession, kind: str, codes: list[str]
) -> dict[str, list[dict[str, Any]]]:
    """方法 / 指标：哪些工作流在 contract 标准键里声明了依赖它（含已停用工作流）。

    返回 {code: [{id, code, name, enabled}]}，只含有依赖的 code。工作流只有十来个，
    一次查出后内存匹配，批量停用确认也只扫一遍。与角色包引用是两条独立的边：
    这里看的是工作流定义当前内容，不是 manifest 快照。
    """
    if kind not in CONTRACT_REF_KEYS.values() or not codes:
        return {}
    wanted = set(codes)
    rows = (
        await session.execute(
            select(WorkflowDef.id, WorkflowDef.code, WorkflowDef.name,
                   WorkflowDef.enabled, WorkflowDef.contract)
            .order_by(WorkflowDef.code)
        )
    ).all()
    out: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        for ref in wanted.intersection(extract_refs(r.contract)[kind]):
            out.setdefault(ref, []).append(
                {"id": r.id, "code": r.code, "name": r.name, "enabled": r.enabled}
            )
    return out


async def list_referencing_role_pack_ids(
    session: AsyncSession, kind: str, code: str
) -> list[dict[str, Any]]:
    """影响域解析（scope_svc）用的资产→角色包反查：与 list_referencing_versions 同口径
    （仅「当前生效」版本：released 或被 active token Pin），但按角色包去重且输出带 id，
    供权限门槛做集合比较。返回 ``[{"id", "code", "name"}]``。"""
    versions = await iter_versions(session)
    pinned_set = await pinned_version_set(session)
    seen: dict[int, dict[str, Any]] = {}
    for _v, rp in _iter_active_referencing(versions, pinned_set, kind, code):
        seen.setdefault(rp.id, {"id": rp.id, "code": rp.code, "name": rp.name})
    return list(seen.values())


async def pinned_version_set(
    session: AsyncSession,
) -> set[tuple[int, str]]:
    """所有"当前被任意 active token Pin"的 (role_pack_id, version)。"""
    rows = (
        await session.execute(
            select(TokenRolePack.role_pack_id, TokenRolePack.pinned_version)
            .join(Token, Token.id == TokenRolePack.token_id)
            .where(
                TokenRolePack.pinned_version.is_not(None),
                Token.status == "active",
            )
            .distinct()
        )
    ).all()
    return {(rp_id, ver) for rp_id, ver in rows}


def is_version_active(
    version: RolePackVersion,
    role_pack_id: int,
    pinned_set: set[tuple[int, str]],
) -> bool:
    """当前发布版（released）或仍被任意 active token Pin 的版本视为"生效中"。"""
    return version.status == "released" or (role_pack_id, version.version) in pinned_set


async def list_asset_impact(
    session: AsyncSession, kind: ImpactKind
) -> dict[str, list[dict[str, Any]]]:
    """资产列表页所需的中性引用摘要：每个 asset code 一份 active_refs 列表。

    只统计「当前生效」的引用（released 或被 active token Pin），不再带 stale 计数；
    stale 视图已下沉到角色包详情页。返回 ``{code: [active_ref, ...]}``。
    """
    asset_codes = (await _load_assets_by_kind(session, kind)).keys()
    versions = await iter_versions(session)
    pinned_set = await pinned_version_set(session)

    impact: dict[str, list[dict[str, Any]]] = {code: [] for code in asset_codes}
    for v, rp in versions:
        is_released = v.status == "released"
        is_pinned = (rp.id, v.version) in pinned_set
        if not (is_released or is_pinned):
            continue
        manifest = v.manifest_json or {}
        for code in manifest_asset_codes(manifest, kind):
            impact.setdefault(code, []).append(
                {
                    "role_pack_code": rp.code,
                    "role_pack_name": rp.name,
                    "version": v.version,
                    "released": is_released,
                    "pinned": is_pinned,
                }
            )
    return impact


async def list_stale_refs_by_version(
    session: AsyncSession, role_pack_id: int
) -> dict[str, list[dict[str, Any]]]:
    """角色包详情页：按版本号返回该角色包每个版本的过时引用明细。

    覆盖**全部版本**（含 draft、被替代版本），不走 is_version_active 过滤；
    运营从角色包视角看「哪个版本要重 compose」。返回 ``{version: [{kind, code, reason}, ...]}``，
    无过时则该 version key 对应空 list。
    """
    assets = await load_all_assets(session)
    rows = (
        await session.execute(
            select(RolePackVersion).where(RolePackVersion.role_pack_id == role_pack_id)
        )
    ).scalars().all()
    return {
        v.version: stale_refs_for_manifest(v.manifest_json or {}, assets)
        for v in rows
    }


async def list_stale_refs_for_released_versions(
    session: AsyncSession,
) -> dict[int, list[dict[str, Any]]]:
    """角色包总览页：仅扫"当前发布中"的版本（status=released），返回 {role_pack_id: stale_refs}。

    上游资产改动后，运营在总览页就能看到哪些已发布角色包需要重 compose，
    不必逐个进详情页核对。无 released 版本或无过时的 pack 不出现在结果里。
    """
    assets = await load_all_assets(session)
    rows = (
        await session.execute(
            select(RolePackVersion).where(RolePackVersion.status == "released")
        )
    ).scalars().all()
    result: dict[int, list[dict[str, Any]]] = {}
    for v in rows:
        refs = stale_refs_for_manifest(v.manifest_json or {}, assets)
        if refs:
            result[v.role_pack_id] = refs
    return result

