from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, require_perm
from vangogh.admin.schemas import (
    ComposeVersionReq,
    CreateRolePackReq,
    DeleteRolePackReq,
    ReplaceVersionAssignmentReq,
    RolePackMetaPatchReq,
    RolePackOperatorBindReq,
)
from vangogh.admin.services import (
    content_svc,
    impact_svc,
    role_pack_operator_svc,
    role_pack_svc,
    scope_svc,
)
from vangogh.common.db import get_session
from vangogh.common.errors import VangoghError
from vangogh.common.models import (
    RolePack,
    RolePackVersion,
    SystemPromptDef,
    TokenRolePack,
)
from vangogh.common.timebase import utc_iso

_RP_READ = Depends(require_perm("role_packs.read"))
_RP_WRITE = Depends(require_perm("role_packs.write"))

# 角色包 code → system_prompt 资产 code 的派生规则常量已提升到 role_pack_svc，
# 与 scope_svc 的影响域反推共用一份定义。
_SYSTEM_PROMPT_CODE_SUFFIX = role_pack_svc.SYSTEM_PROMPT_CODE_SUFFIX

router = APIRouter(prefix="/role-packs", tags=["role_packs"])

# 绑定角色包的运营（principal.scoped_role_pack_id 非 None）在本文件的收敛：
# - 读：只见本角色包，其它一律 404（scope_svc.ensure_role_pack_readable）；
# - 写：只可对本角色包组装版本 / 保存草稿 / 设为发布中（scope_svc.OPERATOR_ROLE_PACK_ACTIONS），
#   且新版本的表范围不得超出当前已发布版本；其余写动作 403。
# 每个写路由都必须调 _guard_write——role_packs.write 这个权限码本身不带范围。


async def _guard_write(
    session: AsyncSession, principal: AdminPrincipal, code: str, action: str
) -> None:
    await scope_svc.ensure_role_pack_action(
        session, code, action, principal.scoped_role_pack_id
    )


async def _guard_read(
    session: AsyncSession, principal: AdminPrincipal, code: str
) -> None:
    await scope_svc.ensure_role_pack_readable(
        session, code, principal.scoped_role_pack_id
    )


@router.post("")
async def create_role_pack(
    req: CreateRolePackReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _RP_WRITE,
):
    await _guard_write(session, principal, req.code, "create")
    dup = (
        await session.execute(select(RolePack).where(RolePack.code == req.code))
    ).scalar_one_or_none()
    if dup:
        raise VangoghError("ROLE_PACK_EXISTS", f"{req.code} 已存在", 409)
    row = RolePack(code=req.code, name=req.name, description=req.description, status="draft")
    session.add(row)

    # 角色包与 system_prompt 资产一对一硬绑定：code 派生自角色包 code，
    # 由 compose_version 强引用，运营在资产管理页填入正文。
    sp_code = f"{req.code}{_SYSTEM_PROMPT_CODE_SUFFIX}"
    sp_name = f"{req.name} · 系统提示词"
    session.add(
        SystemPromptDef(
            code=sp_code,
            name=sp_name,
            content="",
            enabled=True,
            content_hash=content_svc.compute_system_prompt_hash(
                name=sp_name, content=""
            ),
        )
    )

    await session.commit()
    return {"id": row.id, "code": row.code, "system_prompt_code": sp_code}


@router.get("")
async def list_role_packs(
    archived: bool | None = Query(
        None,
        description=(
            "None=只看在用（status != archived，默认）；"
            "True=只看已归档；False 等价默认。"
        ),
    ),
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _RP_READ,
):
    stmt = select(RolePack)
    if principal.scoped_role_pack_id is not None:
        stmt = stmt.where(RolePack.id == principal.scoped_role_pack_id)
    if archived is True:
        stmt = stmt.where(RolePack.status == "archived")
    else:
        stmt = stmt.where(RolePack.status != "archived")
    rows = (await session.execute(stmt)).scalars().all()
    # 当前发布版本的过时引用：只在"在用"视图扫一次；归档包没有 released，跳过。
    stale_by_pack_id: dict[int, list[dict]] = (
        {}
        if archived is True
        else await impact_svc.list_stale_refs_for_released_versions(session)
    )
    def _row(r: RolePack) -> dict:
        stale = stale_by_pack_id.get(r.id, [])
        return {
            "id": r.id,
            "code": r.code,
            "name": r.name,
            "description": r.description,
            "current_version": r.current_version,
            "status": r.status,
            "current_version_stale_refs": stale,
            "current_version_stale_ref_count": len(stale),
        }

    return [_row(r) for r in rows]


@router.get("/{code}")
async def get_role_pack(
    code: str,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _RP_READ,
):
    role = (
        await session.execute(select(RolePack).where(RolePack.code == code))
    ).scalar_one_or_none()
    if role is None or (
        principal.scoped_role_pack_id is not None
        and role.id != principal.scoped_role_pack_id
    ):
        raise VangoghError("ROLE_PACK_NOT_FOUND", f"{code} 不存在", 404)
    versions = (
        await session.execute(
            select(RolePackVersion)
            .where(RolePackVersion.role_pack_id == role.id)
            .order_by(RolePackVersion.id.desc())
        )
    ).scalars().all()

    # 按 (role_pack_id, pinned_version) 聚合一次，避免每个版本单查
    pinned_rows = (
        await session.execute(
            select(TokenRolePack.pinned_version, func.count())
            .where(TokenRolePack.role_pack_id == role.id)
            .where(TokenRolePack.pinned_version.isnot(None))
            .group_by(TokenRolePack.pinned_version)
        )
    ).all()
    pinned_count_by_version: dict[str, int] = {v: c for v, c in pinned_rows}

    # 过时引用按版本聚合：覆盖全部版本（含 draft）。
    stale_by_version = await impact_svc.list_stale_refs_by_version(session, role.id)

    return {
        "id": role.id,
        "code": role.code,
        "name": role.name,
        "description": role.description,
        "current_version": role.current_version,
        "status": role.status,
        "versions": [
            {
                "version": v.version,
                "status": v.status,
                "checksum": v.checksum,
                "change_summary": v.change_summary,
                "released_at": utc_iso(v.released_at),
                "ever_released_at": utc_iso(v.ever_released_at),
                "pinned_count": pinned_count_by_version.get(v.version, 0),
                "stale_refs": stale_by_version.get(v.version, []),
                "stale_ref_count": len(stale_by_version.get(v.version, [])),
            }
            for v in versions
        ],
    }


@router.patch("/{code}")
async def patch_role_pack(
    code: str,
    req: RolePackMetaPatchReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _RP_WRITE,
):
    """修改角色包的 name / description 元数据（role_packs 表，非 manifest 快照）。

    description 通常是路由摘要文案。修改后立即对客户端 /vangogh:ask 的差异探针
    （读 list_role_packs）可见；但要让客户端缓存的 manifest_json["description"] 也更新，
    仍需 compose 新的 role_pack_version 并 release。"""
    await _guard_write(session, principal, code, "patch_meta")
    return await role_pack_svc.patch_role_pack_meta(
        session,
        code,
        name=req.name,
        description=req.description,
    )


@router.delete("/{code}")
async def delete_role_pack(
    code: str,
    req: DeleteRolePackReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _RP_WRITE,
):
    await _guard_write(session, principal, code, "archive")
    return await role_pack_svc.archive_role_pack(session, code, req.confirmation_code)


@router.post("/{code}/restore")
async def restore_role_pack(
    code: str,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _RP_WRITE,
):
    await _guard_write(session, principal, code, "restore")
    return await role_pack_svc.restore_role_pack(session, code)


@router.post("/{code}/versions")
async def compose_version(
    code: str,
    req: ComposeVersionReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _RP_WRITE,
):
    await _guard_write(session, principal, code, "compose")
    await scope_svc.ensure_table_acl_within_released(
        session,
        role_code=code,
        table_acl=req.table_acl,
        scope_role_pack_id=principal.scoped_role_pack_id,
    )
    return await role_pack_svc.compose_version(session, code, req)


@router.put("/{code}/versions/{version}")
async def update_draft_version(
    code: str,
    version: str,
    req: ComposeVersionReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _RP_WRITE,
):
    """覆盖保存一个未发布、未被 pin 过的草稿版本（原地更新 manifest）。"""
    await _guard_write(session, principal, code, "update_draft")
    if req.version != version:
        raise VangoghError(
            "VERSION_MISMATCH",
            "覆盖保存不允许更改版本号",
            422,
            {"path_version": version, "body_version": req.version},
        )
    await scope_svc.ensure_table_acl_within_released(
        session,
        role_code=code,
        table_acl=req.table_acl,
        scope_role_pack_id=principal.scoped_role_pack_id,
    )
    return await role_pack_svc.update_draft_version(session, code, version, req)


@router.post("/{code}/versions/{version}/release")
async def set_current_version(
    code: str,
    version: str,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _RP_WRITE,
):
    """将该版本设为"发布中"，同 role_pack 下其他 released 版本会自动回落为 draft。

    返回字段 `previous_released_version`：被自动回退为 draft 的旧版本号（无则为 null），
    供前端在成功 toast 中提示用户自动发生的回退动作。
    """
    await _guard_write(session, principal, code, "release")
    if principal.scoped_role_pack_id is not None:
        # 发布才是表范围的真正闸门：草稿可能出自全量运营 apply 的扩表提案，或是更早的
        # 宽范围版本——这类版本的发布同样要全量运营来做。
        manifest = (
            await session.execute(
                select(RolePackVersion.manifest_json)
                .join(RolePack, RolePack.id == RolePackVersion.role_pack_id)
                .where(RolePack.code == code, RolePackVersion.version == version)
            )
        ).scalar_one_or_none()
        if manifest is not None:
            await scope_svc.ensure_table_acl_within_released(
                session,
                role_code=code,
                table_acl=manifest.get("table_acl") or [],
                scope_role_pack_id=principal.scoped_role_pack_id,
            )
    result = await role_pack_svc.release_version(session, code, version)
    return {"ok": True, **result}


@router.post("/{code}/versions/{version}/unrelease")
async def unrelease_version(
    code: str,
    version: str,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _RP_WRITE,
):
    """把已发布版本下线：version released → draft，role active → draft。

    pin 关系保留；如需归档角色包仍需先解除 token 绑定（与 archive 校验一致）。
    """
    await _guard_write(session, principal, code, "unrelease")
    return await role_pack_svc.unrelease_version(session, code, version)


@router.put("/{code}/versions/{version}/assignment")
async def replace_version_assignment(
    code: str,
    version: str,
    req: ReplaceVersionAssignmentReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _RP_WRITE,
):
    """全量替换该版本下的 pin 列表（PUT 语义）。"""
    await _guard_write(session, principal, code, "assignment")
    result = await role_pack_svc.replace_version_assignment(
        session, code, version, req.token_ids
    )
    return {"ok": True, **result}


@router.get("/{code}/bound-tokens")
async def list_bound_tokens(
    code: str,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _RP_READ,
):
    """列出已绑定该角色包的 token 及其 pinned_version，供指派 UI 使用。"""
    await _guard_read(session, principal, code)
    return await role_pack_svc.list_bound_tokens(session, code)


@router.get("/{code}/operator")
async def get_role_pack_operator(
    code: str,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _RP_READ,
):
    """查询该角色包绑定的后台运营（1:1）；未绑定返回 {"bound": false}。"""
    await _guard_read(session, principal, code)
    return await role_pack_operator_svc.get_operator(session, code)


@router.put("/{code}/operator")
async def bind_role_pack_operator(
    code: str,
    req: RolePackOperatorBindReq,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _RP_WRITE,
):
    """绑定/换绑角色运营（PUT 替换语义），自动挂载内置「角色运营」后台角色。"""
    await _guard_write(session, principal, code, "bind_operator")
    return await role_pack_operator_svc.bind_operator(
        session, code, req.admin_user_id, operator=principal.username
    )


@router.delete("/{code}/operator")
async def unbind_role_pack_operator(
    code: str,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _RP_WRITE,
):
    """解绑角色运营（幂等），自动卸载内置「角色运营」后台角色。"""
    await _guard_write(session, principal, code, "unbind_operator")
    return await role_pack_operator_svc.unbind_operator(
        session, code, operator=principal.username
    )


@router.get("/{code}/versions/{version}/manifest")
async def get_version_manifest(
    code: str,
    version: str,
    session: AsyncSession = Depends(get_session),
    principal: AdminPrincipal = _RP_READ,
):
    role = (
        await session.execute(select(RolePack).where(RolePack.code == code))
    ).scalar_one_or_none()
    if role is None or (
        principal.scoped_role_pack_id is not None
        and role.id != principal.scoped_role_pack_id
    ):
        raise VangoghError("ROLE_PACK_NOT_FOUND", f"{code} 不存在", 404)
    v = (
        await session.execute(
            select(RolePackVersion).where(
                RolePackVersion.role_pack_id == role.id,
                RolePackVersion.version == version,
            )
        )
    ).scalar_one_or_none()
    if v is None:
        raise VangoghError("VERSION_NOT_FOUND", f"版本 {version} 不存在", 404)
    return v.manifest_json
