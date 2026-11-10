"""query_service.run_guarded_select 共享管道单测。

守护点：MCP / 对外取数 / 后台试跑三种 actor 的审计字段归位（token_hash /
role_pack_id / data_app_id 各归各位），返回结构与 LIMIT 透明度字段不回归，
失败路径审计照写。渲染函数的注入防护同步在此覆盖。
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import duckdb
import pytest

from vangogh.common.errors import ForbiddenColumn, ForbiddenTable
from vangogh.common.models import AuditLog, TablesMeta
from vangogh.common.sql_guard import RoleACL
from vangogh.gateway.query_service import (
    QueryActor,
    _build_render_policy,
    render_template,
    run_guarded_select,
)
from tests.unit.fake_db import FakeResult, FakeSession


def _tables_meta_row(name: str, columns: list[str]) -> TablesMeta:
    """用真模型当替身：字段改名时测试会立刻爆，手搓 stub 只会静默通过。"""
    return TablesMeta(
        name=name,
        schema_name="main",
        sensitivity="internal",
        columns_json=[{"name": c} for c in columns],
    )


@pytest.fixture
def tmp_business_duckdb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "biz.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("CREATE TABLE main.t_sales(id INT, amount INT)")
    con.execute("INSERT INTO main.t_sales VALUES (1,100),(2,200)")
    con.close()

    from vangogh.common.config import BusinessDuckdbCfg, get_config

    cfg = get_config()
    monkeypatch.setattr(
        cfg,
        "business_duckdb",
        BusinessDuckdbCfg(
            database=str(db_path),
            allowed_schemas=["main"],
            query_timeout_ms=5000,
            row_limit=100,
            default_limit=50,
        ),
    )
    return db_path


_ACL = RoleACL(role_code="app:bi", allowed_tables={"t_sales": ["*"]}, row_filters={})


def _audit_rows(session: FakeSession) -> list[AuditLog]:
    return [r for r in session.added if isinstance(r, AuditLog)]


def test_external_actor_audit_fields(tmp_business_duckdb: Path):
    session = FakeSession([FakeResult()])  # TablesMeta 查询返回空（无脱敏）
    actor = QueryActor(token_hash="kh" * 32, data_app_id=7, role_code="app:bi")
    out = asyncio.run(
        run_guarded_select(
            session,  # type: ignore[arg-type]
            actor,
            _ACL,
            "SELECT id, amount FROM t_sales ORDER BY id",
            "api.query",
            audit_details={"app_code": "bi"},
        )
    )
    assert out["columns"] == ["id", "amount"]
    assert out["row_count"] == 2
    assert out["auto_limit_applied"] is True  # 未带 LIMIT → 自动注入
    (audit,) = _audit_rows(session)
    assert audit.data_app_id == 7
    assert audit.role_pack_id is None
    assert audit.tool == "api.query"
    assert audit.ok == 1
    assert audit.details == {"app_code": "bi"}


def test_mcp_actor_audit_fields(tmp_business_duckdb: Path):
    session = FakeSession([FakeResult()])
    actor = QueryActor(token_hash="th" * 32, role_pack_id=5, role_code="ecom-ops")
    asyncio.run(
        run_guarded_select(
            session,  # type: ignore[arg-type]
            actor,
            _ACL,
            "SELECT id FROM t_sales LIMIT 1",
            "run_query",
        )
    )
    (audit,) = _audit_rows(session)
    assert audit.role_pack_id == 5
    assert audit.data_app_id is None
    assert audit.token_hash == "th" * 32


def test_forbidden_table_writes_failure_audit(tmp_business_duckdb: Path):
    session = FakeSession()
    actor = QueryActor(data_app_id=7, role_code="app:bi")
    with pytest.raises(ForbiddenTable):
        asyncio.run(
            run_guarded_select(
                session,  # type: ignore[arg-type]
                actor,
                _ACL,
                "SELECT * FROM t_secret",
                "admin.data_app.dry_run",
                audit_details={"actor": "ops"},
            )
        )
    (audit,) = _audit_rows(session)
    assert audit.ok == 0
    assert audit.err_code == "FORBIDDEN_TABLE"
    assert audit.data_app_id == 7
    assert audit.details == {"actor": "ops"}


async def test_render_template_escapes_literals():
    """legacy（纯 :name）模式的回归锚点——断言与历史实现逐字相同。

    这条用例的价值就在于"不变"：Jinja2 渲染层上线后，不含 Jinja 定界符的老模板
    必须继续走原来的字面量替换路径，行为零变化。
    """
    sql = await render_template(
        FakeSession([FakeResult([])]),
        RoleACL(role_code="ops", allowed_tables={"t": ["*"]}),
        "SELECT * FROM t WHERE dt = :dt AND name = :name AND n = :n",
        {"dt": "20260603", "name": "o'brien", "n": 3},
    )
    assert "dt = '20260603'" in sql
    assert "name = 'o''brien'" in sql
    assert "n = 3" in sql


async def test_render_template_legacy_no_prefix_collision():
    """:dt 不得污染 :dt_range——旧实现的逐参数 str.replace 必然踩这个坑。"""
    sql = await render_template(
        FakeSession([FakeResult([])]),
        RoleACL(role_code="ops", allowed_tables={"t": ["*"]}),
        "SELECT * FROM t WHERE dt = :dt AND r = :dt_range AND x = a::VARCHAR",
        {"dt": "1", "dt_range": "7d"},
    )
    assert "dt = '1'" in sql
    assert "r = '7d'" in sql
    # ::CAST 不能被当成占位符吃掉
    assert "a::VARCHAR" in sql


async def test_render_template_jinja_smoke(tmp_business_duckdb: Path) -> None:
    """Jinja 模式：数组展开 + 标识符白名单 + 值位置转义一次跑通。"""
    session = FakeSession(
        [
            FakeResult(
                [
                    _tables_meta_row("t_sales", ["id", "amount"])
                ]
            )
        ]
    )
    sql = await render_template(
        session,
        RoleACL(role_code="ops", allowed_tables={"t_sales": ["*"]}),
        "SELECT {% for c in cols %}{{ c }}{% if not loop.last %}, {% endif %}{% endfor %} "
        "FROM t_sales WHERE id = '{{ ident }}'",
        {"cols": ["id", "amount"], "ident": "o'brien"},
        params_schema=[
            {"name": "cols", "type": "array", "items_type": "string"},
            {"name": "ident", "type": "string"},
        ],
        template_code="tpl_smoke",
    )
    assert "SELECT id, amount FROM t_sales" in sql
    assert "id = 'o''brien'" in sql
    assert "{{" not in sql and "{%" not in sql


async def test_build_render_policy_from_tables_meta() -> None:
    """白名单 = 表元数据列并集 − 禁列并集（禁列取全局并集，见函数注释）。"""
    session = FakeSession(
        [
            FakeResult(
                [
                    _tables_meta_row("a", ["x", "secret"]),
                    _tables_meta_row("b", ["y"]),
                ]
            )
        ]
    )
    policy = await _build_render_policy(
        session,
        RoleACL(role_code="ops", allowed_tables={"a": ["*", "!secret"], "b": ["*"]}),
    )
    assert policy.allowed_identifiers == frozenset({"x", "y"})
    assert policy.denied_identifiers == frozenset({"secret"})


# ---------------------------------------------------------------------------
# 受限表重写在网关链路里真的生效（PRD §7.2.4）
# ---------------------------------------------------------------------------
#
# 这里守的不是重写算法本身（那在 test_sql_rewrite.py），而是**网关有没有把列清单
# 喂下去**。传空 dict 的话禁列会被交集掉、重写退化成 no-op，防护静默失效且没有任何
# 报错——是最值得钉死的一条。


_DENY_ACL = RoleACL(
    role_code="ecom-ur-analyst",
    allowed_tables={"t_sales": ["!amount"]},
    row_filters={},
)


def test_denied_column_blocked_through_gateway(tmp_business_duckdb: Path):
    """经完整网关链路查禁列：拿到的必须是权限错误，不是"列不存在"。"""
    session = FakeSession([FakeResult([_tables_meta_row("t_sales", ["id", "amount"])])])
    actor = QueryActor(token_hash="th" * 32, role_pack_id=5, role_code="ecom-ur-analyst")
    with pytest.raises(ForbiddenColumn):
        asyncio.run(
            run_guarded_select(
                session,  # type: ignore[arg-type]
                actor,
                _DENY_ACL,
                # 表别名前缀：检查层判不出归属，必须由重写层 + 错误回译接住
                "SELECT s.amount FROM t_sales s",
                "run_query",
            )
        )
    (audit,) = _audit_rows(session)
    assert audit.ok == 0
    assert audit.err_code == "FORBIDDEN_COLUMN"


def test_allowed_column_still_flows_through_gateway(tmp_business_duckdb: Path):
    session = FakeSession([FakeResult([_tables_meta_row("t_sales", ["id", "amount"])])])
    actor = QueryActor(token_hash="th" * 32, role_pack_id=5, role_code="ecom-ur-analyst")
    out = asyncio.run(
        run_guarded_select(
            session,  # type: ignore[arg-type]
            actor,
            _DENY_ACL,
            "SELECT s.id FROM t_sales s",
            "run_query",
        )
    )
    assert out["columns"] == ["id"]
    assert out["row_count"] == 2


def test_select_star_through_gateway_drops_denied_column(tmp_business_duckdb: Path):
    """SELECT * 经网关拿到的是裁过的列集，与 describe_table 展示的一致。"""
    session = FakeSession([FakeResult([_tables_meta_row("t_sales", ["id", "amount"])])])
    actor = QueryActor(token_hash="th" * 32, role_pack_id=5, role_code="ecom-ur-analyst")
    out = asyncio.run(
        run_guarded_select(
            session,  # type: ignore[arg-type]
            actor,
            _DENY_ACL,
            "SELECT * FROM t_sales",
            "run_query",
        )
    )
    assert out["columns"] == ["id"]
