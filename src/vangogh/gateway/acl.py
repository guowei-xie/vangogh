"""按 role_pack / data_app 加载 RoleACL，及数据应用模板白名单解析。"""
from __future__ import annotations

from typing import Iterable, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.errors import TemplateNotFound
from vangogh.common.models import (
    DataAppTableAcl,
    DataAppTemplate,
    RolePack,
    SqlTemplate,
    TableAcl,
)
from vangogh.common.sql_guard import RoleACL


class _AclRow(Protocol):
    table_name: str
    allowed_columns: list[str]
    row_filter_sql: str | None


def _rows_to_acl(rows: Iterable[_AclRow], role_code: str) -> RoleACL:
    """ACL 行 → RoleACL 的唯一构建点（TableAcl / DataAppTableAcl 同构）。

    列采用**黑名单语义**：授权某表即默认可查其全部列；allowed_columns 为
    None / 空 / 含普通列名或 "*" 均不构成限制。管理员若要禁查个别列，在
    allowed_columns 中加入 "!列名" 条目（如 ["!id_card", "!phone"]）。
    """
    allowed: dict[str, list[str]] = {}
    filters: dict[str, str] = {}
    for r in rows:
        cols = list(r.allowed_columns) if r.allowed_columns else ["*"]
        allowed[r.table_name] = cols
        if r.row_filter_sql:
            filters[r.table_name] = r.row_filter_sql
    return RoleACL(role_code=role_code, allowed_tables=allowed, row_filters=filters)


async def load_role_acl(session: AsyncSession, role: RolePack) -> RoleACL:
    """从 table_acl 表加载角色的表/列/行过滤配置，构建 RoleACL 传给 sql_guard。"""
    rows = (
        await session.execute(
            select(TableAcl).where(TableAcl.role_pack_id == role.id)
        )
    ).scalars().all()
    return _rows_to_acl(rows, role.code)


def app_role_code(app_code: str) -> str:
    """数据应用在 ``role_code`` 列里的写法：``app:<应用 code>``。

    前缀让 FORBIDDEN_TABLE 等错误信息可读且可辨来源，也让分析层能把应用的行
    与真实角色包的行分开。**格式只此一处定义**——对外链路里有不加载 ACL 的路由
    （/templates 直接 join 白名单表），补埋点时若各自拼一遍字符串，这一列迟早
    会长出第二种写法。
    """
    return f"app:{app_code}"


async def load_app_acl(
    session: AsyncSession, app_id: int, app_code: str
) -> RoleACL:
    """从 data_app_table_acl 加载数据应用的 ACL；语义与 load_role_acl 完全一致。

    role_code 的格式见 :func:`app_role_code`；下游一律读 ``acl.role_code``。
    """
    rows = (
        await session.execute(
            select(DataAppTableAcl).where(DataAppTableAcl.app_id == app_id)
        )
    ).scalars().all()
    return _rows_to_acl(rows, app_role_code(app_code))


async def resolve_app_template(
    session: AsyncSession, app_id: int, template_code: str
) -> SqlTemplate:
    """数据应用模板白名单解析：在白名单内且资产 enabled，否则 TemplateNotFound。

    对外路由与后台试跑共用本函数——试跑的前提是与线上走同一套校验；
    单条 JOIN 完成白名单成员判断与模板加载。
    """
    row = (
        await session.execute(
            select(SqlTemplate)
            .join(DataAppTemplate, DataAppTemplate.template_code == SqlTemplate.code)
            .where(DataAppTemplate.app_id == app_id)
            .where(SqlTemplate.code == template_code)
            .where(SqlTemplate.enabled.is_(True))
        )
    ).scalars().first()
    if row is None:
        raise TemplateNotFound(template_code)
    return row
