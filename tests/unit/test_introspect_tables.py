"""``tables_svc.list_business_tables`` 的单测。

服务端业务库 schema 反射的唯一"全库表名出口"，路由 ``GET /_introspect/duckdb/tables``
是它的薄包装。这层一旦回归，agent 在批量起 ``table_doc`` 提案前的盘点能力直接断掉。
"""
from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from vangogh.admin.services import tables_svc
from vangogh.common.errors import BusinessDbUnavailable


@pytest.fixture
def tmp_business_duckdb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """提供一个带两张表的 duckdb 业务库，并把 config 指过去。"""
    db_path = tmp_path / "biz.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("CREATE TABLE main.t_alpha(a INT)")
    con.execute("CREATE TABLE main.t_beta(b INT)")
    con.close()

    from vangogh.common.config import BusinessDuckdbCfg, get_config

    cfg = get_config()
    monkeypatch.setattr(
        cfg,
        "business_duckdb",
        BusinessDuckdbCfg(
            database=str(db_path),
            allowed_schemas=["main"],
        ),
    )
    return db_path


def test_list_business_tables_happy_path(tmp_business_duckdb: Path):
    rows = tables_svc.list_business_tables()
    # 按 (schema, name) 升序，且只返回 allowed_schemas 内的 BASE TABLE
    assert rows == [
        {"name": "t_alpha", "schema": "main"},
        {"name": "t_beta", "schema": "main"},
    ]


def test_list_business_tables_empty_allowed_returns_empty(
    tmp_business_duckdb: Path, monkeypatch: pytest.MonkeyPatch
):
    from vangogh.common.config import BusinessDuckdbCfg, get_config

    cfg = get_config()
    monkeypatch.setattr(
        cfg,
        "business_duckdb",
        BusinessDuckdbCfg(
            database=str(tmp_business_duckdb),
            allowed_schemas=[],
        ),
    )
    # 空 allowed_schemas 不应退化为列全库，避免跨 schema 信息泄漏
    assert tables_svc.list_business_tables() == []


def test_list_business_tables_filters_by_allowed_schemas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db_path = tmp_path / "biz.duckdb"
    con = duckdb.connect(str(db_path))
    con.execute("CREATE SCHEMA ops")
    con.execute("CREATE TABLE main.in_main(a INT)")
    con.execute("CREATE TABLE ops.in_ops(b INT)")
    con.close()

    from vangogh.common.config import BusinessDuckdbCfg, get_config

    cfg = get_config()
    monkeypatch.setattr(
        cfg,
        "business_duckdb",
        BusinessDuckdbCfg(
            database=str(db_path),
            allowed_schemas=["main"],
        ),
    )
    rows = tables_svc.list_business_tables()
    assert rows == [{"name": "in_main", "schema": "main"}]


def test_list_business_tables_db_unavailable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from vangogh.common.config import BusinessDuckdbCfg, get_config

    cfg = get_config()
    monkeypatch.setattr(
        cfg,
        "business_duckdb",
        BusinessDuckdbCfg(database=""),
    )
    with pytest.raises(BusinessDbUnavailable):
        tables_svc.list_business_tables()
