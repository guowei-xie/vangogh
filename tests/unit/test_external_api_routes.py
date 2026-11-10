"""对外取数路由（/api/v1）行为单测。

直接调用路由 handler（auth 依赖以 (ctx, session) 元组注入），
守护点：free_sql 关闭时 /query 403、模板白名单外 403、
/me 返回授权范围快照、describe_table 剔除禁查列。
"""
from __future__ import annotations

import pytest

from vangogh.common.config import get_config, reset_config_cache
from vangogh.common.errors import ForbiddenTable, FreeSqlDisabled, VangoghError, TemplateNotFound
from vangogh.common.models import AuditLog, DataAppTableAcl, SqlTemplate, TablesMeta
from vangogh.gateway.external_api.auth import ApiKeyCtx
from vangogh.gateway.external_api.routes import (
    RunQueryBody,
    RunTemplateBody,
    describe_table,
    list_tables,
    me,
    run_query,
    run_template,
)
from tests.unit.fake_db import FakeResult, FakeSession


def _ctx(**overrides) -> ApiKeyCtx:
    defaults = dict(
        app_id=7,
        app_code="bi-report",
        key_id=11,
        key_hash="kh" * 32,
        key_prefix="dak_abc12345",
        allow_free_sql=False,
        rate_per_second=None,
        rate_per_minute=None,
    )
    defaults.update(overrides)
    return ApiKeyCtx(**defaults)


def _acl_row(table: str, cols: list[str] | None = None) -> DataAppTableAcl:
    return DataAppTableAcl(
        app_id=7, table_name=table, allowed_columns=cols or ["*"], row_filter_sql=None
    )


async def test_run_query_403_when_free_sql_disabled():
    with pytest.raises(FreeSqlDisabled) as exc:
        await run_query(RunQueryBody(sql="SELECT 1"), auth=(_ctx(), FakeSession()))
    assert exc.value.code == "FREE_SQL_DISABLED"
    assert exc.value.http_status == 403


async def test_run_template_403_when_not_whitelisted():
    # 白名单 JOIN 查询无结果 → TemplateNotFound；快速失败，不再查 ACL
    session = FakeSession([FakeResult([])])
    with pytest.raises(TemplateNotFound):
        await run_template(
            "tpl_ghost", RunTemplateBody(params={}), auth=(_ctx(), session)
        )
    assert len(session.statements) == 1


async def test_me_returns_grant_snapshot():
    session = FakeSession(
        [
            FakeResult([_acl_row("t_sales"), _acl_row("t_cost")]),  # ACL
            FakeResult(["tpl_daily"]),                              # 模板白名单
        ]
    )
    out = await me(auth=(_ctx(allow_free_sql=True), session))
    assert out["app_code"] == "bi-report"
    assert out["allow_free_sql"] is True
    assert out["tables"] == ["t_cost", "t_sales"]
    assert out["template_codes"] == ["tpl_daily"]
    assert out["rate_limit"]["per_second"] >= 1


async def test_describe_table_strips_denied_columns():
    meta = TablesMeta(
        name="t_sales",
        schema_name="main",
        columns_json=[
            {"name": "id", "type": "INT"},
            {"name": "phone", "type": "VARCHAR"},
        ],
        sensitivity="internal",
        description="销售表",
    )
    session = FakeSession(
        [
            FakeResult([_acl_row("t_sales", ["!phone"])]),  # ACL：禁查 phone
            FakeResult([meta]),
        ]
    )
    out = await describe_table("t_sales", auth=(_ctx(), session))
    assert [c["name"] for c in out["columns"]] == ["id"]


async def test_describe_table_forbidden_outside_acl():
    session = FakeSession([FakeResult([_acl_row("t_sales")])])
    with pytest.raises(ForbiddenTable) as exc:
        await describe_table("t_secret", auth=(_ctx(), session))
    # 错误信息带 app: 前缀标识来源
    assert exc.value.details["role_code"] == "app:bi-report"


# --------------------- 元数据接口埋点（[audit] log_external_meta） ---------------------
#
# 这四个接口此前一条审计都不写，于是「数据应用」视角的工具构成只有 api.query 与
# api.run_template 两根柱子，与客户端侧的全工具口径不对等。开关默认关闭：打开会让
# 对外调用量出现一次台阶（历史没有这些记录），需在灰度时点上说明。


def _audit_rows(session: FakeSession) -> list[AuditLog]:
    return [r for r in session.added if isinstance(r, AuditLog)]


@pytest.fixture
def meta_audit_on(monkeypatch):
    reset_config_cache()
    monkeypatch.setattr(get_config().audit, "log_external_meta", True)
    yield
    reset_config_cache()


async def test_list_tables_writes_audit_when_switch_on(meta_audit_on):
    session = FakeSession([FakeResult([_acl_row("ads_orders")]), FakeResult([])])
    await list_tables(auth=(_ctx(), session))
    (row,) = _audit_rows(session)
    assert row.tool == "api.list_tables"
    assert row.data_app_id == 7
    # role_code 与取数行同列同格式，分析层才不必分两套口径
    assert row.role_code == "app:bi-report"
    assert row.ok == 1
    assert row.details["app_code"] == "bi-report"


async def test_me_writes_audit_when_switch_on(meta_audit_on):
    session = FakeSession([FakeResult([_acl_row("ads_orders")]), FakeResult([])])
    await me(auth=(_ctx(), session))
    (row,) = _audit_rows(session)
    assert row.tool == "api.me"
    assert row.data_app_id == 7


async def test_describe_table_audit_carries_table_name(meta_audit_on):
    session = FakeSession(
        [
            FakeResult([_acl_row("ads_orders")]),
            FakeResult(
                [
                    TablesMeta(
                        name="ads_orders",
                        schema_name="main",
                        columns_json=[{"name": "id", "type": "INT"}],
                        sensitivity="internal",
                    )
                ]
            ),
        ]
    )
    await describe_table("ads_orders", auth=(_ctx(), session))
    (row,) = _audit_rows(session)
    assert row.tool == "api.describe_table"
    assert row.details["table"] == "ads_orders"


async def test_no_audit_when_switch_off():
    """默认关闭时行为与这一层不存在时完全一致。"""
    reset_config_cache()
    assert get_config().audit.log_external_meta is False
    session = FakeSession([FakeResult([_acl_row("ads_orders")]), FakeResult([])])
    await list_tables(auth=(_ctx(), session))
    assert not _audit_rows(session)


async def test_failed_meta_call_is_audited_with_err_code(meta_audit_on):
    """失败也要落库——错误码分布图靠它，否则只看得见成功的调用。"""
    session = FakeSession([FakeResult([_acl_row("ads_orders")]), FakeResult([])])
    with pytest.raises(ForbiddenTable) as exc:
        await describe_table("ads_secret", auth=(_ctx(), session))
    (row,) = _audit_rows(session)
    assert row.ok == 0
    assert row.err_code == exc.value.code


async def test_audit_failure_never_breaks_the_response(meta_audit_on):
    """埋点是旁路能力：写审计炸了也必须把接口结果原样返回。"""

    class ExplodingSession(FakeSession):
        def add(self, obj):
            if isinstance(obj, AuditLog):
                raise RuntimeError("db down")
            super().add(obj)

    session = ExplodingSession([FakeResult([_acl_row("ads_orders")]), FakeResult([])])
    result = await list_tables(auth=(_ctx(), session))
    assert isinstance(result, list)


async def test_query_routes_are_not_double_audited(meta_audit_on):
    """取数路由由 run_guarded_select 自审计，包装层不得重复写。

    同一次调用落两条会让调用量与成功率口径翻倍——与 MCP 侧 ToolDef.self_audited
    防的是同一件事。
    """
    import inspect

    from vangogh.gateway.external_api import routes as mod

    for fn in (mod.run_query, mod.run_template):
        assert "audit_api_call" not in inspect.getsource(fn), (
            f"{fn.__name__} 已由 run_guarded_select 自审计，不应再包 audit_api_call"
        )


# ---------------------------------------------------------------------------
# 模板渲染层：确认对外取数链路与 MCP 链路的口径一致
# ---------------------------------------------------------------------------
# 三条链路共用 query_service.render_template，但各自传 params_schema 的方式不同，
# 漏传就会退化成"无 schema"从而拒渲染（或更糟：跳过白名单）。这两条守住对外链路。


def _tpl_row(sql: str, params_schema: list[dict] | None) -> SqlTemplate:
    return SqlTemplate(code="tpl_dim", name="维度模板", sql=sql, params_schema=params_schema)


async def test_run_template_rejects_unknown_param_key():
    """未声明的参数 key 必须报错而不是静默丢弃。"""
    session = FakeSession(
        [
            FakeResult([_tpl_row("SELECT * FROM t_sales WHERE a='{{ v }}'", [{"name": "v"}])]),
            FakeResult([_acl_row("t_sales")]),
        ]
    )
    with pytest.raises(VangoghError) as exc:
        await run_template(
            "tpl_dim",
            RunTemplateBody(params={"v": "x", "typo": 1}),
            auth=(_ctx(), session),
        )
    assert exc.value.code == "TEMPLATE_PARAM_INVALID"
    assert "typo" in exc.value.message


async def test_run_template_rejects_identifier_not_whitelisted():
    """标识符位置的参数必须过白名单——对外链路不能比 MCP 链路松。"""
    session = FakeSession(
        [
            FakeResult([_tpl_row("SELECT {{ c }} FROM t_sales", [{"name": "c"}])]),
            FakeResult([_acl_row("t_sales")]),
            FakeResult([TablesMeta(
                    name="t_sales",
                    schema_name="main",
                    sensitivity="internal",
                    columns_json=[{"name": "id"}, {"name": "amount"}],
                )]),
        ]
    )
    with pytest.raises(VangoghError) as exc:
        await run_template(
            "tpl_dim", RunTemplateBody(params={"c": "secret_col"}), auth=(_ctx(), session)
        )
    assert exc.value.code == "TEMPLATE_PARAM_INVALID"
