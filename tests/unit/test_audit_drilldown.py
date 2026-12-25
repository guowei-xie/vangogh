"""审计中心「调用明细」的筛选契约。

守的是看板下钻的承诺：从客户端视角点一个数字过来，明细里的条件必须和
看板聚合时用的是同一套 WHERE，否则条数对不上，运营就不知道该信哪个。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy.dialects import mysql

from vangogh.admin.routes.audit import AuditFilter, count_tables
from vangogh.admin.services.analytics.scopes import ClientScope
from vangogh.common.audit_source import CallSource

_T0 = datetime(2026, 11, 1)
_T1 = datetime(2026, 12, 1)


def _sql(conds: list) -> set[str]:
    return {
        str(c.compile(dialect=mysql.dialect(), compile_kwargs={"literal_binds": True}))
        for c in conds
    }


def test_client_drilldown_matches_lens_where():
    scope = ClientScope(start=_T0, end=_T1, granularity="day", role_code="ecom-ops")
    f = AuditFilter(source=CallSource.CLIENT, role_code="ecom-ops", from_ts=_T0, to_ts=_T1)
    assert _sql(f.conds()) == _sql(scope.conds())


def test_role_filter_uses_role_code_column():
    """元数据类工具只写 role_code，按 role_pack_id 过滤会漏掉它们。"""
    (sql,) = _sql(AuditFilter(role_code="ecom-ops").conds())
    assert "role_code" in sql
    assert "role_pack_id" not in sql


def test_table_ok_slow_filters_are_pushed_into_sql():
    sql = " AND ".join(_sql(AuditFilter(table="ads_x", ok=False, slow=True).conds()))
    assert "JSON_CONTAINS" in sql.upper()
    assert "ok = 0" in sql
    assert "latency_ms > 5000" in sql


def test_time_window_is_right_open():
    sql = " AND ".join(_sql(AuditFilter(from_ts=_T0, to_ts=_T1).conds()))
    assert ">=" in sql and "ts <" in sql and "<=" not in sql


def test_empty_filter_has_no_conditions():
    assert AuditFilter().conds() == []


def test_count_tables_dedups_within_one_call():
    out = count_tables([["a", "a", "b"], ["a"], None, []])
    assert out == [{"key": "a", "calls": 2}, {"key": "b", "calls": 1}]


def test_data_app_audit_strips_sql_text():
    # 应用详情的调用记录只要 data_apps.read；SQL 原文只给 audit.read 在审计中心看
    from vangogh.admin.services.data_app_svc import _without_sql

    assert _without_sql({"sql": "select 1", "sql_truncated": True, "template_code": "t"}) == {
        "template_code": "t"
    }
    assert _without_sql(None) is None
