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

读（提案列表 / 详情）不收敛，本模块不参与任何 GET 过滤。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.services import impact_svc
from vangogh.admin.services.role_pack_svc import (
    GLOBAL_SYSTEM_PROMPT_CODE,
    SYSTEM_PROMPT_CODE_SUFFIX,
)
from vangogh.common.errors import ScopeDenied
from vangogh.common.models import RolePack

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
) -> None:
    """两级门槛的共享骨架：scope=None 放行；全局资产拒；否则由 allowed(scope) 裁决。

    两个门槛只在 allowed 谓词与失败 reason 上不同。"""
    if scope_role_pack_id is None:
        return
    scope = await resolve_affected_role_packs(session, target_kind, target_code)
    if scope.globally_scoped:
        reason = "global_asset"
    elif allowed(scope):
        return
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
) -> None:
    """落地门槛：scope=None 放行；全局资产拒；影响域 ⊆ {绑定角色}（含空集）放行。"""
    await _ensure_scope(
        session,
        target_kind=target_kind,
        target_code=target_code,
        scope_role_pack_id=scope_role_pack_id,
        allowed=lambda s: s.role_pack_ids <= {scope_role_pack_id},
        reason="land",
    )
