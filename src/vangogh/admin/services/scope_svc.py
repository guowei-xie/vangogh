"""写动作影响域（角色包）解析与门槛校验。

绑定角色包的运营（AdminPrincipal.scoped_role_pack_id 非 None）在提案链路与资产直写
路由上的权限收敛：写动作的影响对象必须落在其绑定角色包内；超管与未绑定运营
（scope=None）一律首行早退、零开销。

两级门槛：
- 参与门槛（ensure_can_participate）：create proposal / add revision / select revision。
  影响域为空（全新 / 无归属资产）或绑定角色 ∈ 影响域即放行——允许对共享资产提案。
- 落地门槛（ensure_can_land）：apply / reject 提案、资产直写（POST/PATCH/enable/disable）。
  影响域 ⊆ {绑定角色}（含空集）才放行——影响其他角色的动作只能由全量视角运营执行。

资产归属口径与 impact_svc 一致：只算「当前生效」版本（released 或被 active token Pin）
的 manifest 引用；仅存在于 draft manifest 的引用不构成影响域。

读的收敛（仅绑定运营）：角色包只见本角色（ensure_role_pack_readable），提案只见与本角色
有关的（is_proposal_visible），其他角色的专属系统提示词不可读（is_foreign_role_prompt）。
指标 / 方法 / SQL 模板 / 工作流 / 表元数据保持全量可读，便于复用。

角色包动作：绑定运营只可对本角色包执行 OPERATOR_ROLE_PACK_ACTIONS 里的动作，且新版本的
表范围不得超出当前已发布版本（ensure_table_acl_within_released）。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.schemas import TableAclEntry
from vangogh.admin.services import impact_svc
from vangogh.admin.services.role_pack_svc import (
    GLOBAL_SYSTEM_PROMPT_CODE,
    SYSTEM_PROMPT_CODE_SUFFIX,
)
from vangogh.common.errors import ScopeDenied, VangoghError
from vangogh.common.models import (
    ChangeProposal,
    Feedback,
    FeedbackMaterial,
    RolePack,
    RolePackVersion,
)
from vangogh.common.sql_guard import parse_denied_columns

# 归属由 manifest 引用表达的资产类：直接走 impact_svc 反查。
_MANIFEST_KINDS = frozenset(
    {"metric", "method", "sql_template", "workflow", "table_doc"}
)
# 归属就是 target_code 对应角色包本身的提案类。
_ROLE_PACK_KINDS = frozenset({"role_pack_version", "role_pack_meta"})


@dataclass(frozen=True)
class AffectedScope:
    """一次写动作的影响域。globally_scoped=True 表示全局资产（system_agent /
    平台全局系统提示词），对绑定运营参与、落地一律拒绝。"""

    role_packs: list[dict[str, Any]]  # [{"id", "code", "name"}]，已去重
    globally_scoped: bool = False

    @property
    def role_pack_ids(self) -> set[int]:
        return {rp["id"] for rp in self.role_packs}


async def _load_role_pack_row(
    session: AsyncSession, role_code: str
) -> dict[str, Any] | None:
    rp = (
        await session.execute(select(RolePack).where(RolePack.code == role_code))
    ).scalar_one_or_none()
    if rp is None:
        return None
    return {"id": rp.id, "code": rp.code, "name": rp.name}


async def resolve_affected_role_packs(
    session: AsyncSession, target_kind: str, target_code: str
) -> AffectedScope:
    """解析 (target_kind, target_code) 的影响角色包集合。

    role_pack 类 target_code 不存在时返回空集——存在性错误（ROLE_PACK_NOT_FOUND 等）
    由调用方既有校验先行，本函数不重复抛。
    """
    if target_kind == "system_agent":
        return AffectedScope(role_packs=[], globally_scoped=True)
    if target_kind in _ROLE_PACK_KINDS:
        rp = await _load_role_pack_row(session, target_code)
        return AffectedScope(role_packs=[rp] if rp else [])
    if target_kind == "system_prompt":
        # 全局提示词判定必须先于后缀约定——它本身也以 __system_prompt 结尾。
        if target_code == GLOBAL_SYSTEM_PROMPT_CODE:
            return AffectedScope(role_packs=[], globally_scoped=True)
        packs: dict[int, dict[str, Any]] = {}
        # code 约定 `{role_code}__system_prompt` 与 manifest 反查取并集：
        # 前者覆盖角色包已建但尚无 released 版本的窗口期。
        if target_code.endswith(SYSTEM_PROMPT_CODE_SUFFIX):
            role_code = target_code[: -len(SYSTEM_PROMPT_CODE_SUFFIX)]
            rp = await _load_role_pack_row(session, role_code)
            if rp is not None:
                packs[rp["id"]] = rp
        for ref in await impact_svc.list_referencing_role_pack_ids(
            session, "system_prompt", target_code
        ):
            packs.setdefault(ref["id"], ref)
        return AffectedScope(role_packs=list(packs.values()))
    if target_kind in _MANIFEST_KINDS:
        refs = await impact_svc.list_referencing_role_pack_ids(
            session, target_kind, target_code
        )
        return AffectedScope(role_packs=refs)
    # 未知 kind 按全局资产处理（拒绝绑定运营）：宁可误拒也不能静默放行绕过收敛。
    return AffectedScope(role_packs=[], globally_scoped=True)


async def _ensure_scope(
    session: AsyncSession,
    *,
    target_kind: str,
    target_code: str,
    scope_role_pack_id: int | None,
    allowed: Callable[[AffectedScope], bool],
    reason: str,
) -> AffectedScope | None:
    """两级门槛的共享骨架：scope=None 放行；全局资产拒；否则由 allowed(scope) 裁决。

    两个门槛只在 allowed 谓词与失败 reason 上不同。放行时返回解析出的影响域
    （scope=None 早退返回 None），供调用方接着做归属判断而不必重查。"""
    if scope_role_pack_id is None:
        return None
    scope = await resolve_affected_role_packs(session, target_kind, target_code)
    if scope.globally_scoped:
        reason = "global_asset"
    elif allowed(scope):
        return scope
    raise ScopeDenied(
        target_kind=target_kind,
        target_code=target_code,
        affected_role_packs=scope.role_packs,
        reason=reason,
    )


async def ensure_can_participate(
    session: AsyncSession,
    *,
    target_kind: str,
    target_code: str,
    scope_role_pack_id: int | None,
) -> None:
    """参与门槛：scope=None 放行；全局资产拒；影响域为空或包含绑定角色放行。"""
    await _ensure_scope(
        session,
        target_kind=target_kind,
        target_code=target_code,
        scope_role_pack_id=scope_role_pack_id,
        allowed=lambda s: not s.role_packs or scope_role_pack_id in s.role_pack_ids,
        reason="participate",
    )


async def ensure_can_land(
    session: AsyncSession,
    *,
    target_kind: str,
    target_code: str,
    scope_role_pack_id: int | None,
    proposal: ChangeProposal | None = None,
    actor: str | None = None,
) -> None:
    """落地门槛：scope=None 放行；全局资产拒；影响域 ⊆ {绑定角色}（含空集）放行。

    传了 proposal（apply / reject 提案）时，影响域为空还要过归属判断：无归属的提案
    只有创建人本人、或来源素材 / 反馈属本角色的绑定运营可以落地，否则任何绑定运营
    都能处置别的角色刚提的新资产提案。资产直写不传 proposal，不受这条约束。"""
    scope = await _ensure_scope(
        session,
        target_kind=target_kind,
        target_code=target_code,
        scope_role_pack_id=scope_role_pack_id,
        allowed=lambda s: s.role_pack_ids <= {scope_role_pack_id},
        reason="land",
    )
    if scope is None or proposal is None or scope.role_packs:
        return
    if not await _proposal_owned(session, proposal, scope_role_pack_id, actor):
        raise ScopeDenied(
            target_kind=target_kind,
            target_code=target_code,
            affected_role_packs=[],
            reason="not_owner",
        )


# ---------------- 提案可见性 ----------------
async def _proposal_owned(
    session: AsyncSession,
    proposal: ChangeProposal,
    scope_role_pack_id: int,
    actor: str | None,
) -> bool:
    """无归属提案（影响域为空）是否属于该绑定运营：本人创建，或来源素材 / 反馈属本角色。"""
    if actor and proposal.created_by == actor:
        return True
    if proposal.source_material_id is not None:
        rp_id = (
            await session.execute(
                select(FeedbackMaterial.role_pack_id).where(
                    FeedbackMaterial.id == proposal.source_material_id
                )
            )
        ).scalar_one_or_none()
        if rp_id == scope_role_pack_id:
            return True
    if proposal.source_feedback is not None:
        rp_id = (
            await session.execute(
                select(Feedback.role_pack_id).where(
                    Feedback.id == proposal.source_feedback
                )
            )
        ).scalar_one_or_none()
        if rp_id == scope_role_pack_id:
            return True
    return False


async def is_proposal_visible(
    session: AsyncSession,
    proposal: ChangeProposal,
    *,
    scope_role_pack_id: int | None,
    actor: str | None,
    cache: dict[tuple[str, str], AffectedScope] | None = None,
) -> bool:
    """提案对查看者是否可见。scope=None 全量可见。

    绑定运营：全局资产提案不可见；影响域含本角色可见（共享资产的提案也看得到，
    与参与门槛一致）；影响域为空按归属判断；其余（只影响别的角色）不可见。
    cache 供列表在一次请求内复用同一目标的影响域。"""
    if scope_role_pack_id is None:
        return True
    key = (proposal.target_kind, proposal.target_code)
    scope = cache.get(key) if cache is not None else None
    if scope is None:
        scope = await resolve_affected_role_packs(session, *key)
        if cache is not None:
            cache[key] = scope
    if scope.globally_scoped:
        return False
    if scope.role_packs:
        return scope_role_pack_id in scope.role_pack_ids
    return await _proposal_owned(session, proposal, scope_role_pack_id, actor)


# ---------------- 角色包 ----------------
# 下放给绑定运营的角色包写动作（仅限本角色包）。其余写动作——新建、改名称描述、
# 归档 / 恢复、下线版本、pin 指派、绑定 / 解绑运营——只有全量视角运营可做。
# 日后要多下放一项，只改这一处。
OPERATOR_ROLE_PACK_ACTIONS: frozenset[str] = frozenset(
    {"compose", "update_draft", "release"}
)


def _role_pack_not_found(code: str) -> VangoghError:
    # 与路由既有的不存在错误同形：范围外的角色包对绑定运营等同不存在（防枚举）。
    return VangoghError("ROLE_PACK_NOT_FOUND", f"{code} 不存在", 404)


async def ensure_role_pack_readable(
    session: AsyncSession, code: str, scope_role_pack_id: int | None
) -> None:
    """绑定运营只能读本角色包；其它角色包一律 404。不存在的 code 交给调用方既有校验。"""
    if scope_role_pack_id is None:
        return
    rp = await _load_role_pack_row(session, code)
    if rp is not None and rp["id"] != scope_role_pack_id:
        raise _role_pack_not_found(code)


async def ensure_role_pack_action(
    session: AsyncSession, code: str, action: str, scope_role_pack_id: int | None
) -> None:
    """角色包写动作门槛：scope=None 放行；他人角色包 404；非下放动作 403。"""
    if scope_role_pack_id is None:
        return
    rp = await _load_role_pack_row(session, code)
    if rp is not None and rp["id"] != scope_role_pack_id:
        raise _role_pack_not_found(code)
    if action in OPERATOR_ROLE_PACK_ACTIONS:
        return
    raise ScopeDenied(
        target_kind="role_pack",
        target_code=code,
        affected_role_packs=[rp] if rp else [],
        reason="role_pack_action",
        extra={"action": action, "allowed_actions": sorted(OPERATOR_ROLE_PACK_ACTIONS)},
    )


def _acl_entry(entry: Any) -> tuple[str, set[str], str | None]:
    """table_acl 条目（TableAclEntry 或 dict）→ (表名, 禁查列集合, 行过滤)。

    dict 一律先过 TableAclEntry 归一化：提案修订里存的是原始 payload，禁查列可能写在
    `denied_columns` 这个输入别名里，直接读 `allowed_columns` 会把它当成「没有禁查列」，
    把一份没放开任何列的版本误判成扩权。"""
    if isinstance(entry, dict):
        entry = TableAclEntry.model_validate(entry)
    data = entry.model_dump()
    row_filter = (data.get("row_filter_sql") or "").strip() or None
    return (
        data["table_name"],
        parse_denied_columns(data.get("allowed_columns")),
        row_filter,
    )


async def ensure_table_acl_within_released(
    session: AsyncSession,
    *,
    role_code: str,
    table_acl: list[Any],
    scope_role_pack_id: int | None,
) -> None:
    """绑定运营组装 / 发布的版本，表范围不得超出本角色当前已发布版本。

    超出的三种情形：新增了表；某张表的禁查列比基线少（放开了列）；行过滤与基线不同
    （改过滤条件可能放宽可见行，服务端不判方向，一律视为超出）。
    没有已发布版本时基线为空：角色的首次发布须由全量视角运营完成。
    """
    if scope_role_pack_id is None:
        return
    released = (
        await session.execute(
            select(RolePackVersion.manifest_json)
            .join(RolePack, RolePack.id == RolePackVersion.role_pack_id)
            .where(RolePack.code == role_code)
            .where(RolePackVersion.status == "released")
        )
    ).scalar_one_or_none()
    baseline = {
        name: (denied, row_filter)
        for name, denied, row_filter in map(
            _acl_entry, (released or {}).get("table_acl") or []
        )
    }
    added_tables: list[str] = []
    opened_columns: dict[str, list[str]] = {}
    changed_filters: list[str] = []
    for name, denied, row_filter in map(_acl_entry, table_acl or []):
        if name not in baseline:
            added_tables.append(name)
            continue
        base_denied, base_filter = baseline[name]
        if opened := sorted(base_denied - denied):
            opened_columns[name] = opened
        if row_filter != base_filter:
            changed_filters.append(name)
    if not (added_tables or opened_columns or changed_filters):
        return
    raise ScopeDenied(
        target_kind="role_pack_version",
        target_code=role_code,
        affected_role_packs=[],
        reason="acl_expand",
        extra={
            "added_tables": sorted(added_tables),
            "opened_columns": opened_columns,
            "changed_row_filters": sorted(changed_filters),
            "has_released_version": released is not None,
        },
    )


# ---------------- 他人专属系统提示词 ----------------
async def bound_role_code(
    session: AsyncSession, scope_role_pack_id: int | None
) -> str | None:
    if scope_role_pack_id is None:
        return None
    return (
        await session.execute(
            select(RolePack.code).where(RolePack.id == scope_role_pack_id)
        )
    ).scalar_one_or_none()


def is_foreign_role_prompt(code: str, own_role_code: str | None) -> bool:
    """code 是否为「别的角色」的专属系统提示词（`<role_code>__system_prompt`）。

    平台全局提示词不算——它会合进每个角色的提示词，绑定运营需要看得到。"""
    if code == GLOBAL_SYSTEM_PROMPT_CODE or not code.endswith(SYSTEM_PROMPT_CODE_SUFFIX):
        return False
    return code[: -len(SYSTEM_PROMPT_CODE_SUFFIX)] != own_role_code
