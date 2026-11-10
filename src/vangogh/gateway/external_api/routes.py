"""对外取数 REST 路由（/api/v1/*）。

响应结构与 MCP 工具对齐（columns/rows/row_count/elapsed_ms/auto_limit_*），
错误体由 gateway 的 VangoghError handler 统一渲染（{"error": {code,message,details}}）。
表元数据投影、模板白名单解析、执行管道均复用共享实现（query_service / acl），
与 MCP 链路及后台试跑保持同一口径。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select

from vangogh.common.errors import FreeSqlDisabled
from vangogh.common.models import DataAppTemplate, SqlTemplate
from vangogh.common.sql_guard import RoleACL
from vangogh.gateway.acl import load_app_acl, resolve_app_template
from vangogh.gateway.audit import truncate_params
from vangogh.gateway.external_api._audit import audit_api_call
from vangogh.gateway.external_api.auth import ApiKeyCtx, api_auth_dep
from vangogh.gateway.query_service import (
    QueryActor,
    describe_table_for_acl,
    list_tables_for_acl,
    render_template_row,
    run_guarded_select,
)
from vangogh.gateway.rate_limit import resolve_app_limits

router = APIRouter(prefix="/api/v1", tags=["external-api"])

_AUTH = Depends(api_auth_dep)


class RunTemplateBody(BaseModel):
    params: dict[str, Any] = Field(default_factory=dict)


class RunQueryBody(BaseModel):
    sql: str


def _actor(ctx: ApiKeyCtx, acl: RoleACL) -> QueryActor:
    # token_hash 复用审计表既有列存 key_hash（同为 64 位 SHA256）；
    # role_code 取 acl.role_code（"app:<code>" 格式的唯一定义在 load_app_acl）
    return QueryActor(
        token_hash=ctx.key_hash,
        data_app_id=ctx.app_id,
        role_code=acl.role_code,
    )


@router.get("/me")
async def me(auth=_AUTH) -> dict[str, Any]:
    """应用自检：对接方联调第一步，确认凭证有效与授权范围。"""
    ctx, session = auth
    async with audit_api_call(session, ctx, "api.me"):
        acl = await load_app_acl(session, ctx.app_id, ctx.app_code)
        template_codes = (
            await session.execute(
                select(DataAppTemplate.template_code)
                .where(DataAppTemplate.app_id == ctx.app_id)
                .order_by(DataAppTemplate.template_code)
            )
        ).scalars().all()
        per_second, per_minute = resolve_app_limits(
            ctx.rate_per_second, ctx.rate_per_minute
        )
        return {
            "app_code": ctx.app_code,
            "allow_free_sql": ctx.allow_free_sql,
            "tables": sorted(acl.allowed_tables.keys()),
            "template_codes": list(template_codes),
            "rate_limit": {"per_second": per_second, "per_minute": per_minute},
        }


@router.get("/tables")
async def list_tables(auth=_AUTH) -> list[dict[str, Any]]:
    """列出应用 ACL 内的业务表元数据（不含字段明细）。"""
    ctx, session = auth
    async with audit_api_call(session, ctx, "api.list_tables") as rec:
        acl = await load_app_acl(session, ctx.app_id, ctx.app_code)
        tables = await list_tables_for_acl(session, acl)
        rec.rows = len(tables)
        return tables


@router.get("/tables/{table_name}")
async def describe_table(table_name: str, auth=_AUTH) -> dict[str, Any]:
    """返回指定表的字段元数据，列已按应用 ACL 过滤（黑名单列剔除）。"""
    ctx, session = auth
    async with audit_api_call(
        session, ctx, "api.describe_table", extra={"table": table_name}
    ):
        acl = await load_app_acl(session, ctx.app_id, ctx.app_code)
        return await describe_table_for_acl(session, acl, table_name)


@router.get("/templates")
async def list_templates(auth=_AUTH) -> list[dict[str, Any]]:
    """列出应用白名单内且 enabled 的 SQL 模板（含参数 schema）。"""
    ctx, session = auth
    async with audit_api_call(session, ctx, "api.list_templates") as rec:
        rows = (
            await session.execute(
                select(SqlTemplate)
                .join(
                    DataAppTemplate,
                    DataAppTemplate.template_code == SqlTemplate.code,
                )
                .where(DataAppTemplate.app_id == ctx.app_id)
                .where(SqlTemplate.enabled.is_(True))
                .order_by(SqlTemplate.code)
            )
        ).scalars().all()
        rec.rows = len(rows)
        return [
            {
                "code": r.code,
                "name": r.name,
                "description": r.description or "",
                "params_schema": r.params_schema or [],
            }
            for r in rows
        ]


@router.post("/templates/{template_code}/run")
async def run_template(
    template_code: str, body: RunTemplateBody, auth=_AUTH
) -> dict[str, Any]:
    """模板取数：白名单校验 → 参数渲染 → 共享安全管道执行。

    先校验白名单（便宜、联调期高频失败点），通过后再加载 ACL。
    """
    ctx, session = auth
    row = await resolve_app_template(session, ctx.app_id, template_code)
    acl = await load_app_acl(session, ctx.app_id, ctx.app_code)
    sql = await render_template_row(session, acl, row, body.params)
    return await run_guarded_select(
        session,
        _actor(ctx, acl),
        acl,
        sql,
        "api.run_template",
        audit_details=ctx.audit_details()
        | {"template_code": template_code, "params": truncate_params(body.params)},
    )


@router.post("/query")
async def run_query(body: RunQueryBody, auth=_AUTH) -> dict[str, Any]:
    """自由 SQL 取数（SELECT only）；需应用开启 allow_free_sql。"""
    ctx, session = auth
    if not ctx.allow_free_sql:
        raise FreeSqlDisabled(ctx.app_code)
    acl = await load_app_acl(session, ctx.app_id, ctx.app_code)
    return await run_guarded_select(
        session,
        _actor(ctx, acl),
        acl,
        body.sql,
        "api.query",
        audit_details=ctx.audit_details(),
    )
