"""内容资产 CRUD 工厂。

5 类内容资产（metric / sql_template / method / system_prompt / workflow）路由签名同构：
- ``GET    /<prefix>``           列表，附 active_refs（生效中引用的角色包版本）
- ``POST   /<prefix>``           创建（自动 enabled=True、写 content_hash）
- ``GET    /<prefix>/dependents?codes=a,b``  方法 / 指标被哪些工作流在 contract 里声明依赖（批量，停用确认用）
- ``GET    /<prefix>/{id}``      详情，附 references[] + dependent_workflows[]（中性视图）
- ``PATCH  /<prefix>/{id}``      编辑（保存自动重算 content_hash）
- ``POST   /<prefix>/{id}/enable``   翻 enabled=True
- ``POST   /<prefix>/{id}/disable``  翻 enabled=False；停用资产不影响已发布角色包版本

差异只剩 model / 请求 schema / 详情字段 / 错误码 / 资产 kind，全部由 ``AssetCrudSpec`` 描述。
保存时的按 kind 校验（硬：``ASSET_EXTRA_VALIDATORS``；弱：``payload_warnings``）与提案路径共用同一套登记，
新建 / 编辑响应带 ``warnings``。

注意：本模块**不能**加 ``from __future__ import annotations``——路由签名里的 ``req: spec.req_create``
是闭包变量，字符串化后 FastAPI 在模块全局里解析不到，会把请求体当成必填 query 参数，所有新建 / 编辑一律 422。
"""

from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, require_perm
from vangogh.admin.services import content_svc, impact_svc, scope_svc
from vangogh.common.asset_validation import ASSET_COUPLED_FIELDS, ASSET_EXTRA_VALIDATORS
from vangogh.common.contract_refs import payload_warnings
from vangogh.common.db import get_session
from vangogh.common.errors import VangoghError

# 5 类内容资产共用同一组权限码：见 common/permissions.py 的 content_assets.* 设计。
_CA_READ = Depends(require_perm("content_assets.read"))
_CA_WRITE = Depends(require_perm("content_assets.write"))


@dataclass(frozen=True)
class AssetCrudSpec:
    prefix: str  # 形如 "/metrics"
    label: str  # 错误文案 / 日志使用的人类名
    asset_kind: str  # 与 impact_svc / content_svc.hash_for 对齐
    model: Any  # SQLAlchemy 模型类
    req_create: type[BaseModel]
    req_patch: type[BaseModel]
    code_404: str
    code_409: str
    # 详情接口暴露的字段顺序：id/code/name/enabled/content_hash + 资产专属字段
    detail_fields: tuple[str, ...]


def make_asset_router(spec: AssetCrudSpec) -> APIRouter:
    router = APIRouter(tags=["content"])
    model = spec.model

    def _validate(payload: dict[str, Any]) -> None:
        # 与提案 add_revision / apply 同口径：只校验本次收到的字段
        for check in ASSET_EXTRA_VALIDATORS.get(spec.asset_kind, ()):
            check(payload)

    async def _own_role_code(session: AsyncSession, principal: AdminPrincipal) -> str | None:
        """读收敛只针对系统提示词：绑定运营看不到其他角色的专属提示词（列表滤掉、详情 404）。

        其余四类资产全量可读，便于复用；返回 None 表示本次请求不需要过滤
        （非提示词 / 全量视角），调用方零开销跳过。"""
        if spec.asset_kind != "system_prompt":
            return None
        return await scope_svc.bound_role_code(session, principal.scoped_role_pack_id)

    async def _get_or_404(session: AsyncSession, id: int):
        row = (
            await session.execute(select(model).where(model.id == id))
        ).scalar_one_or_none()
        if row is None:
            raise VangoghError(spec.code_404, f"{spec.label} 不存在", 404)
        return row

    @router.get(spec.prefix)
    async def list_assets(
        archived: bool | None = Query(
            None,
            description=(
                "归档过滤：None=只看在用（enabled=True，默认，运营视觉清爽）；"
                "True=只看已归档（enabled=False，归档子页用）；False=显式只看在用。"
            ),
        ),
        session: AsyncSession = Depends(get_session),
        principal: AdminPrincipal = _CA_READ,
    ):
        stmt = select(model).order_by(model.code)
        # 默认（archived 未传）= 只看在用；显式 archived=true 才返回已归档。
        if archived is True:
            stmt = stmt.where(model.enabled.is_(False))
        else:
            stmt = stmt.where(model.enabled.is_(True))
        rows = (await session.execute(stmt)).scalars().all()
        own_code = await _own_role_code(session, principal)
        if own_code is not None:
            rows = [r for r in rows if not scope_svc.is_foreign_role_prompt(r.code, own_code)]
        impact = await impact_svc.list_asset_impact(session, spec.asset_kind)
        return [
            {
                "id": r.id,
                "code": r.code,
                "name": r.name,
                "enabled": r.enabled,
                "active_refs": impact.get(r.code, []),
            }
            for r in rows
        ]

    @router.post(spec.prefix)
    async def create_asset(
        req: spec.req_create,  # type: ignore[valid-type]
        session: AsyncSession = Depends(get_session),
        principal: AdminPrincipal = _CA_WRITE,
    ):
        dup = (
            await session.execute(select(model).where(model.code == req.code))
        ).scalar_one_or_none()
        if dup:
            raise VangoghError(spec.code_409, f"{spec.label} {req.code} 已存在", 409)
        # 全新 code 影响域为空自然放行；这里主要封住绑定运营创建
        # 「他人角色__system_prompt」/ 平台全局提示词的边角。
        await scope_svc.ensure_can_land(
            session,
            target_kind=spec.asset_kind,
            target_code=req.code,
            scope_role_pack_id=principal.scoped_role_pack_id,
        )
        payload = req.model_dump()
        _validate(payload)
        row = model(**payload, enabled=True)
        row.content_hash = content_svc.hash_for(row)
        session.add(row)
        await session.commit()
        return {"id": row.id, "warnings": await payload_warnings(session, spec.asset_kind, payload)}

    # 必须注册在 /{id} 之前，否则 "dependents" 会先被当成 int id 解析失败
    @router.get(spec.prefix + "/dependents")
    async def get_dependents(
        codes: str = Query("", description="逗号分隔的资产 code"),
        session: AsyncSession = Depends(get_session),
        _p: AdminPrincipal = _CA_READ,
    ):
        wanted = list(dict.fromkeys(c.strip() for c in codes.split(",") if c.strip()))
        return await impact_svc.dependent_workflows_by_code(session, spec.asset_kind, wanted)

    @router.get(spec.prefix + "/{id}")
    async def get_asset(
        id: int,
        session: AsyncSession = Depends(get_session),
        principal: AdminPrincipal = _CA_READ,
    ):
        row = await _get_or_404(session, id)
        own_code = await _own_role_code(session, principal)
        if own_code is not None and scope_svc.is_foreign_role_prompt(row.code, own_code):
            raise VangoghError(spec.code_404, f"{spec.label} 不存在", 404)
        refs = await impact_svc.list_referencing_versions(
            session, spec.asset_kind, row.code
        )
        dependents = await impact_svc.dependent_workflows_by_code(
            session, spec.asset_kind, [row.code]
        )
        return {
            **{f: getattr(row, f) for f in spec.detail_fields},
            "references": refs,
            "dependent_workflows": dependents.get(row.code, []),
        }

    @router.patch(spec.prefix + "/{id}")
    async def patch_asset(
        id: int,
        req: spec.req_patch,  # type: ignore[valid-type]
        session: AsyncSession = Depends(get_session),
        principal: AdminPrincipal = _CA_WRITE,
    ):
        row = await _get_or_404(session, id)
        # 直写属落地门槛：被其他角色包引用的资产只能由全量视角运营改（服务端兜底，
        # 不依赖 operate 技能「写走提案」的红线自觉）。
        await scope_svc.ensure_can_land(
            session,
            target_kind=spec.asset_kind,
            target_code=row.code,
            scope_role_pack_id=principal.scoped_role_pack_id,
        )
        changes = req.model_dump(exclude_unset=True)
        coupled = ASSET_COUPLED_FIELDS.get(spec.asset_kind, frozenset())
        if coupled & changes.keys():
            _validate({**{f: getattr(row, f) for f in coupled}, **changes})
        else:
            _validate(changes)
        for k, v in changes.items():
            setattr(row, k, v)
        row.content_hash = content_svc.hash_for(row)
        await session.commit()
        return {"ok": True, "warnings": await payload_warnings(session, spec.asset_kind, changes)}

    @router.post(spec.prefix + "/{id}/enable")
    async def enable_asset(
        id: int,
        session: AsyncSession = Depends(get_session),
        principal: AdminPrincipal = _CA_WRITE,
    ):
        row = await _get_or_404(session, id)
        await scope_svc.ensure_can_land(
            session,
            target_kind=spec.asset_kind,
            target_code=row.code,
            scope_role_pack_id=principal.scoped_role_pack_id,
        )
        row.enabled = True
        await session.commit()
        return {"ok": True}

    @router.post(spec.prefix + "/{id}/disable")
    async def disable_asset(
        id: int,
        session: AsyncSession = Depends(get_session),
        principal: AdminPrincipal = _CA_WRITE,
    ):
        row = await _get_or_404(session, id)
        await scope_svc.ensure_can_land(
            session,
            target_kind=spec.asset_kind,
            target_code=row.code,
            scope_role_pack_id=principal.scoped_role_pack_id,
        )
        row.enabled = False
        await session.commit()
        return {"ok": True}

    return router
