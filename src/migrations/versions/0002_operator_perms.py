"""角色运营：给内置「角色运营」角色补授提案池 / 角色包 / 表元数据权限

Revision ID: 0002_operator_perms
Revises: 0001_initial
Create Date: 2026-12-16

绑定运营要能走完「提案 → apply → 组装版本 → 发布」，内置角色新增五个权限码
（见 common/permissions.py 的 BUILTIN_OPERATOR_ROLE_PERMS）。常量只在下一次绑定时由
ensure_builtin_role 对齐，已绑定的运营要等有人重新绑定才生效，这里直接补行。
角色不存在（从未绑定过运营）时 INSERT ... SELECT 自然空跑，之后首次绑定会按常量建齐。

范围收敛不靠权限码：这些码对绑定运营的实际可做范围由 admin/services/scope_svc.py 限定。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_operator_perms"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

_CODES = (
    "change_proposals.read",
    "change_proposals.write",
    "role_packs.read",
    "role_packs.write",
    "tables.read",
)
_ROLE = "role_pack_operator"


def upgrade() -> None:
    for code in _CODES:
        op.execute(
            sa.text(
                "INSERT INTO vangogh_admin_role_permissions (role_id, permission_code)"
                " SELECT r.id, :code FROM vangogh_admin_roles r"
                " WHERE r.code = :role AND NOT EXISTS ("
                "   SELECT 1 FROM vangogh_admin_role_permissions p"
                "   WHERE p.role_id = r.id AND p.permission_code = :code)"
            ).bindparams(code=code, role=_ROLE)
        )


def downgrade() -> None:
    # 只摘内置角色上的这五个码；其它后台角色持有的同名权限不动。
    for code in _CODES:
        op.execute(
            sa.text(
                "DELETE p FROM vangogh_admin_role_permissions p"
                " JOIN vangogh_admin_roles r ON r.id = p.role_id"
                " WHERE r.code = :role AND p.permission_code = :code"
            ).bindparams(code=code, role=_ROLE)
        )
