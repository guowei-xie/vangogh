"""模型通道截断提示：信息放最前、自动查总行数、误报消除、无 ORDER BY 提示；REST 通道不套上限。"""
from __future__ import annotations

import asyncio

import pytest

from tests.unit import sqlite_business_db
from tests.unit.fake_db import FakeResult, FakeSession
from vangogh.common.sql_guard import RoleACL, count_rewrite
from vangogh.gateway import query_service
from vangogh.gateway.query_service import QueryActor, ResultLimits, run_guarded_select

_ACL = RoleACL(role_code="r", allowed_tables={"t": ["*"]}, row_filters={})
_ACTOR = QueryActor(token_hash="th" * 32, role_pack_id=1, role_code="r")


def _install(monkeypatch, n: int) -> None:
    values = ",".join(f"({i},'v{i}')" for i in range(1, n + 1))
    sqlite_business_db.install(
        monkeypatch, ["CREATE TABLE t(id INT, name TEXT)", f"INSERT INTO t VALUES {values}"]
    )


def _run(sql: str, limits: ResultLimits | None):
    session = FakeSession([FakeResult()])
    out = asyncio.run(run_guarded_select(session, _ACTOR, _ACL, sql, "run_query", limits=limits))  # type: ignore[arg-type]
    return out, session


_L3 = ResultLimits(default_limit=3, max_bytes=1_000_000, max_cell_chars=2000)


def test_gateway_limit_cut_has_total_and_warning_first(monkeypatch) -> None:
    _install(monkeypatch, 10)
    out, session = _run("SELECT id, name FROM t", _L3)
    keys = list(out)
    assert keys[0] == "warning" and keys.index("truncated") < keys.index("rows")
    assert out["truncated"] is True and out["total_rows"] == 10 and out["row_count"] == 3
    assert "共 10 行" in out["warning"] and "ORDER BY" in out["warning"]
    assert "hint" not in out, "处理办法只在 warning 里给一份"
    for k in ("auto_limit_applied", "auto_limit_truncated", "effective_limit", "rows_before_cut", "elapsed_ms"):
        assert k not in out, f"{k} 只进审计，不给模型"
    audit = [r for r in session.added if getattr(r, "tool", None) == "run_query"][0]
    assert "count_ms" in audit.details
    assert audit.details["auto_limit_applied"] is True and audit.details["rows_fetched"] == 3


def test_order_by_present_omits_order_note(monkeypatch) -> None:
    _install(monkeypatch, 10)
    out, _ = _run("SELECT id FROM t ORDER BY id", _L3)
    assert out["truncated"] is True and "没有 ORDER BY" not in out["warning"]


def test_exactly_at_limit_is_not_truncated_when_total_known(monkeypatch) -> None:
    _install(monkeypatch, 3)
    out, _ = _run("SELECT id FROM t", _L3)
    assert out["truncated"] is False and out["total_rows"] == 3
    assert "warning" not in out and "hint" not in out


def test_under_limit_has_no_warning_and_no_count(monkeypatch) -> None:
    _install(monkeypatch, 2)
    called = []
    monkeypatch.setattr(query_service, "_count_total", lambda *a: called.append(a))
    out, _ = _run("SELECT id FROM t", _L3)
    assert out["truncated"] is False and "warning" not in out and not called
    assert out["total_rows"] == 2, "没截断时总数就是返回行数，不是 null"


def test_gateway_cut_returns_only_sample_rows(monkeypatch) -> None:
    _install(monkeypatch, 120)
    big = ResultLimits(default_limit=100, max_bytes=1_000_000, max_cell_chars=2000)
    out, _ = _run("SELECT id FROM t ORDER BY id", big)
    assert out["truncated"] is True and out["total_rows"] == 120
    assert out["row_count"] == query_service.MODEL_SAMPLE_ROWS == len(out["rows"])
    assert "前 50 行样例" in out["warning"] and "导出" in out["warning"]
    assert "更大的 LIMIT" not in out["warning"]


def test_user_limit_rows_are_not_sampled(monkeypatch) -> None:
    _install(monkeypatch, 120)
    big = ResultLimits(default_limit=100, max_bytes=1_000_000, max_cell_chars=2000)
    out, _ = _run("SELECT id FROM t LIMIT 80", big)
    assert out["row_count"] == 80 and out["truncated"] is False and out["limit_reached"] is True


def test_user_limit_reached_is_soft_hint_without_count(monkeypatch) -> None:
    _install(monkeypatch, 10)
    called = []
    monkeypatch.setattr(query_service, "_count_total", lambda *a: called.append(a))
    out, _ = _run("SELECT id FROM t LIMIT 2", _L3)
    assert out["truncated"] is False and out["limit_reached"] is True and "warning" not in out
    assert "你写的 LIMIT" in out["hint"] and not called, "用户自己写的 LIMIT 不去 COUNT"


def test_count_timeout_keeps_main_result(monkeypatch) -> None:
    _install(monkeypatch, 10)
    real = query_service.execute_select

    async def slow_on_count(sql):
        if "COUNT(" in sql.upper():
            raise TimeoutError
        return await real(sql)

    monkeypatch.setattr(query_service, "execute_select", slow_on_count)
    out, _ = _run("SELECT id FROM t", _L3)
    assert out["row_count"] == 3 and out["truncated"] is True and out["total_rows"] is None
    assert "后面还有" in out["warning"] and "COUNT(*)" in out["warning"]


def test_size_cut_uses_fetched_rows_as_total(monkeypatch) -> None:
    _install(monkeypatch, 10)
    tiny = ResultLimits(default_limit=100, max_bytes=60, max_cell_chars=2000)
    out, _ = _run("SELECT id, name FROM t", tiny)
    assert out["truncate_reason"] == "size_limit" and out["total_rows"] == 10
    assert out["row_count"] < 10 and "warning" in out


def test_rest_channel_no_limits_still_flags_row_cut(monkeypatch) -> None:
    _install(monkeypatch, 5)
    from vangogh.common.config import get_config

    monkeypatch.setattr(get_config().business_limits, "default_limit", 5)
    out, _ = _run("SELECT id FROM t", None)
    assert out["row_count"] == 5 and out["truncated"] is True and out["truncate_reason"] == "row_limit"
    assert "warning" not in out and "total_rows" not in out
    monkeypatch.setattr(get_config().business_limits, "default_limit", 50)
    out, _ = _run("SELECT id FROM t", None)
    assert out["truncated"] is False


@pytest.mark.parametrize(
    ("sql", "dialect", "expect"),
    [
        ("SELECT a FROM t LIMIT 5 OFFSET 2", "mysql", "SELECT COUNT(*) FROM (SELECT a FROM t) AS _vangogh_cnt"),
        ("SELECT a FROM t UNION ALL SELECT a FROM u LIMIT 9", "mysql",
         "SELECT COUNT(*) FROM (SELECT a FROM t UNION ALL SELECT a FROM u) AS _vangogh_cnt"),
        ("SELECT * FROM (SELECT a FROM t LIMIT 3) AS s LIMIT 9", "mysql",
         "SELECT COUNT(*) FROM (SELECT * FROM (SELECT a FROM t LIMIT 3) AS s) AS _vangogh_cnt"),
        ("SELECT a FROM t ORDER BY a LIMIT 9", "duckdb", "SELECT COUNT(*) FROM (SELECT a FROM t ORDER BY a) AS _vangogh_cnt"),
    ],
)
def test_count_rewrite(sql, dialect, expect) -> None:
    assert count_rewrite(sql, dialect)[0] == expect


def test_count_rewrite_detects_order() -> None:
    assert count_rewrite("SELECT a FROM t ORDER BY a LIMIT 1")[1] is True
    assert count_rewrite("SELECT a FROM t LIMIT 1")[1] is False
