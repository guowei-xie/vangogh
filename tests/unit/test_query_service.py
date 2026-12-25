"""query_service.run_guarded_select 共享管道单测。

守护点：MCP / 对外取数 / 后台试跑三种 actor 的审计字段归位（token_hash /
role_pack_id / data_app_id 各归各位），返回结构与 LIMIT 透明度字段不回归，
失败路径审计照写。渲染函数的注入防护同步在此覆盖。
"""
from __future__ import annotations

import asyncio

import pytest

from tests.unit import sqlite_business_db
from tests.unit.fake_db import FakeResult, FakeSession
from vangogh.common.config import get_config
from vangogh.common.errors import (
    FIX_BY,
    BackendColumnMissing,
    ColumnNotFound,
    ForbiddenColumn,
    ForbiddenTable,
)
from vangogh.common.models import AuditLog, TablesMeta
from vangogh.common.sql_guard import RoleACL
from vangogh.gateway.query_service import (
    QueryActor,
    _build_render_policy,
    _reclassify_unknown_column,
    render_template,
    run_guarded_select,
)


def _tables_meta_row(name: str, columns: list[str]) -> TablesMeta:
    """用真模型当替身：字段改名时测试会立刻爆，手搓 stub 只会静默通过。"""
    return TablesMeta(
        name=name,
        schema_name="biz",
        sensitivity="internal",
        columns_json=[{"name": c} for c in columns],
    )


@pytest.fixture
def business_db_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    """本地业务库替身（SQLite 执行 MySQL 方言 SQL）。"""
    sqlite_business_db.install(
        monkeypatch,
        [
            "CREATE TABLE t_sales(id INT, amount INT)",
            "INSERT INTO t_sales VALUES (1,100),(2,200)",
        ],
    )


_ACL = RoleACL(role_code="app:bi", allowed_tables={"t_sales": ["*"]}, row_filters={})


def _audit_rows(session: FakeSession) -> list[AuditLog]:
    return [r for r in session.added if isinstance(r, AuditLog)]


@pytest.fixture
def log_sql(monkeypatch: pytest.MonkeyPatch) -> None:
    """打开 SQL 原文审计（默认关闭）。"""
    monkeypatch.setattr(get_config().audit, "log_sql", True)


def test_sql_text_not_audited_by_default(business_db_stub: None):
    """默认只存 payload_hash 摘要，成功与失败都不落 SQL 原文。"""
    session = FakeSession([FakeResult()])
    actor = QueryActor(role_code="ecom-ops")
    asyncio.run(run_guarded_select(session, actor, _ACL, "SELECT id FROM t_sales", "run_query"))  # type: ignore[arg-type]
    with pytest.raises(ForbiddenTable):
        asyncio.run(run_guarded_select(session, actor, _ACL, "SELECT * FROM t_secret", "run_query"))  # type: ignore[arg-type]
    rows = _audit_rows(session)
    assert len(rows) == 2
    for audit in rows:
        assert audit.payload_hash
        assert "sql" not in (audit.details or {})


def test_external_actor_audit_fields(business_db_stub: None, log_sql: None):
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
    assert audit.details["app_code"] == "bi"
    # 记的是守卫改写后实际执行的 SQL（已注入 LIMIT）
    assert "t_sales" in audit.details["sql"]
    assert "LIMIT" in audit.details["sql"].upper()
    assert "sql_truncated" not in audit.details


def test_mcp_actor_audit_fields(business_db_stub: None):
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


def test_forbidden_table_writes_failure_audit(business_db_stub: None, log_sql: None):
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
    assert audit.details == {"actor": "ops", "sql": "SELECT * FROM t_secret"}


def test_with_sql_truncates_long_sql(log_sql: None):
    from vangogh.gateway.audit import AUDIT_SQL_MAX_CHARS, with_sql

    long_sql = "SELECT 1 FROM t WHERE id IN (" + ",".join(["1"] * 5000) + ")"
    out = with_sql({"a": 1}, long_sql)
    assert out is not None
    assert len(out["sql"]) == AUDIT_SQL_MAX_CHARS
    assert out["sql_truncated"] is True
    assert out["a"] == 1
    assert with_sql(None, None) is None
    assert with_sql({"a": 1}, "") == {"a": 1}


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


async def test_render_template_jinja_smoke(business_db_stub: None) -> None:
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
# 受限表重写在网关链路里真的生效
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


def test_denied_column_blocked_through_gateway(business_db_stub: None):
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


def test_allowed_column_still_flows_through_gateway(business_db_stub: None):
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


def test_select_star_through_gateway_drops_denied_column(business_db_stub: None):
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


# --------------------------------------------------------------------------
# 列名写错 ≠ 平台故障
# --------------------------------------------------------------------------


def test_typo_column_is_reported_as_model_error_through_gateway(business_db_stub: None):
    """查一个平台没登记过的列：要引导模型改 SQL，而不是「作为平台故障上报」。"""
    session = FakeSession([FakeResult([_tables_meta_row("t_sales", ["id", "amount"])])])
    actor = QueryActor(token_hash="th" * 32, role_pack_id=5, role_code="ecom-eda-bot")
    with pytest.raises(ColumnNotFound) as exc:
        asyncio.run(run_guarded_select(
            session, actor, _ACL, "SELECT no_such_col FROM t_sales", "run_query"))  # type: ignore[arg-type]
    err = exc.value
    assert err.code == "COLUMN_NOT_FOUND" and FIX_BY[err.code] == "model"
    assert err.details["column"] == "no_such_col" and err.details["tables"] == ["t_sales"]
    assert "describe_table" in err.details["hint"]
    (audit,) = _audit_rows(session)
    assert audit.ok == 0 and audit.err_code == "COLUMN_NOT_FOUND"


def test_registered_but_missing_column_stays_platform_fault():
    """登记过、数据源里却没有：这才是结构漂移，保持平台故障的口径。"""
    meta = {"t_sales": _tables_meta_row("t_sales", ["id", "Amount", "dropped_col"])}
    err = BackendColumnMissing("dropped_col")
    assert _reclassify_unknown_column(err, meta, ["t_sales"]) is err
    # 列名大小写不敏感（MySQL）
    err = BackendColumnMissing("amount")
    assert _reclassify_unknown_column(err, meta, ["t_sales"]) is err


def test_unknown_column_needs_complete_metadata_to_blame_the_model():
    meta = {"t_sales": _tables_meta_row("t_sales", ["id"]), "t_empty": _tables_meta_row("t_empty", [])}
    err = BackendColumnMissing("x")
    # 有表没登记字段清单、或元数据缺行：判不了，保持原样
    assert _reclassify_unknown_column(err, meta, ["t_sales", "t_empty"]) is err
    assert _reclassify_unknown_column(err, meta, ["t_sales", "t_other"]) is err
    assert _reclassify_unknown_column(err, {}, []) is err
    # join 的两张表都登记了、都没有这个列
    meta["t_empty"] = _tables_meta_row("t_empty", ["k"])
    out = _reclassify_unknown_column(err, meta, ["t_sales", "t_empty", "t_sales"])
    assert out.code == "COLUMN_NOT_FOUND" and out.details["tables"] == ["t_sales", "t_empty"]
    other = ForbiddenTable("secret", "r")
    assert _reclassify_unknown_column(other, meta, ["t_sales"]) is other
