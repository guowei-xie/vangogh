from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.admin.auth import AdminPrincipal, require_perm
from vangogh.admin.schemas import (
    CreateTokenReq,
    CreateTokenResp,
    ReplaceTokenRolesReq,
    TokenDetailResp,
    UpdateTokenExpiresReq,
)
from vangogh.admin.services import plugin_build_svc, tokens_svc
from vangogh.common.db import get_session
from vangogh.common.models import RolePack, Token, TokenRolePack
from vangogh.common.timebase import utc_iso

router = APIRouter(prefix="/tokens", tags=["tokens"])

_TOKENS_READ = Depends(require_perm("tokens.read"))
_TOKENS_WRITE = Depends(require_perm("tokens.write"))


@router.post("", response_model=CreateTokenResp)
async def create_token(
    req: CreateTokenReq,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _TOKENS_WRITE,
):
    resp = await tokens_svc.create_or_bind_token(session, req)
    if resp.new_token:
        resp.install_channels = plugin_build_svc.install_channels_for_token()
    return resp


@router.get("")
async def list_tokens(
    user_label: str | None = Query(default=None),
    archived: bool | None = Query(
        default=None,
        description=(
            "None=只看在用（status=active，默认）；True=只看已停用（revoked/expired）；"
            "False 等价默认。"
        ),
    ),
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _TOKENS_READ,
):
    stmt = select(Token)
    if user_label:
        stmt = stmt.where(Token.user_label == user_label)
    if archived is True:
        stmt = stmt.where(Token.status.in_(("revoked", "expired")))
    else:
        stmt = stmt.where(Token.status == "active")
    rows = (await session.execute(stmt)).scalars().all()

    if not rows:
        return []

    token_ids = [r.id for r in rows]
    bindings = (
        await session.execute(
            select(TokenRolePack.token_id, RolePack.code)
            .join(RolePack, RolePack.id == TokenRolePack.role_pack_id)
            .where(TokenRolePack.token_id.in_(token_ids))
        )
    ).all()
    codes_by_token: dict[int, list[str]] = {r.id: [] for r in rows}
    for token_id, code in bindings:
        codes_by_token[token_id].append(code)

    return [
        {
            "id": r.id,
            "user_label": r.user_label,
            "status": r.status,
            "expires_at": utc_iso(r.expires_at),
            "oa_ref": r.oa_ref,
            "created_at": r.created_at,
            "role_pack_codes": codes_by_token[r.id],
        }
        for r in rows
    ]


@router.get("/{token_id}", response_model=TokenDetailResp)
async def get_token(
    token_id: int,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _TOKENS_READ,
):
    return await tokens_svc.get_token_detail(session, token_id)


@router.post("/{token_id}/regenerate")
async def regenerate_token(
    token_id: int,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _TOKENS_WRITE,
):
    """重新生成 token 明文（原 token 立即失效，新值仅返回一次）。"""
    result = await tokens_svc.regenerate_token(session, token_id)
    return {
        **result,
        "install_channels": [
            c.model_dump() for c in plugin_build_svc.install_channels_for_token()
        ],
    }


@router.post("/{token_id}/revoke")
async def revoke_token(
    token_id: int,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _TOKENS_WRITE,
):
    result = await tokens_svc.revoke_token(session, token_id)
    return {"ok": True, **result}


@router.patch("/{token_id}/expires")
async def update_token_expires(
    token_id: int,
    req: UpdateTokenExpiresReq,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _TOKENS_WRITE,
):
    """修改 token 有效期。expires_at=null 表示永久不过期。"""
    result = await tokens_svc.update_token_expires(session, token_id, req.expires_at)
    return {"ok": True, **result}


@router.put("/{token_id}/roles")
async def replace_token_roles(
    token_id: int,
    req: ReplaceTokenRolesReq,
    session: AsyncSession = Depends(get_session),
    _p: AdminPrincipal = _TOKENS_WRITE,
):
    """全量替换该 token 的角色包绑定（PUT 语义）。"""
    stats = await tokens_svc.replace_token_roles(
        session, token_id, req.role_pack_codes, req.oa_ref
    )
    return {"ok": True, **stats}
