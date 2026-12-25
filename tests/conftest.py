"""测试公用 fixture。"""
from __future__ import annotations

import pytest

from vangogh.common.sql_guard import RoleACL


@pytest.fixture
def ops_acl() -> RoleACL:
    return RoleACL(
        role_code="ops_analyst",
        # 黑名单语义：默认全列可查；"!secret_score" 显式禁查该列
        allowed_tables={
            "dwd_biz_revenue": ["*", "!secret_score"],
            "dwd_biz_cost": ["*"],
        },
        row_filters={},
    )


@pytest.fixture
def sales_ops_acl() -> RoleACL:
    return RoleACL(
        role_code="sales_ops_analyst",
        allowed_tables={"dwd_sales_order": ["*"]},
        row_filters={"dwd_sales_order": "dept_id = 1"},
    )


@pytest.fixture
def fulfillment_acl() -> RoleACL:
    return RoleACL(
        role_code="fulfillment_analyst",
        allowed_tables={
            "dwd_order_shipment": ["order_id", "warehouse_id", "dt", "status"],
            "dwd_order_delivery": ["order_id", "user_id", "dt", "delivered"],
        },
        row_filters={},
    )


@pytest.fixture(autouse=True)
def _reset_mcp_rate_limiter(monkeypatch: pytest.MonkeyPatch) -> None:
    """限流计数是进程内全局状态：每个测试用新的计数器，避免用例之间互相累计。"""
    from vangogh.gateway import rate_limit

    monkeypatch.setattr(rate_limit, "_mcp", rate_limit.BurstLimiter())


@pytest.fixture(autouse=True)
def _isolate_codex_home(tmp_path_factory, monkeypatch):
    """Codex 客户端同步时会把角色写成 $CODEX_HOME/skills 下的技能：测试一律指到临时目录，绝不碰真实 ~/.codex。"""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path_factory.mktemp("codex-home")))
