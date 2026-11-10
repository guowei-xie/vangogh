"""业务库文件被同步替换（写新文件 + rename 覆盖）后应读到新文件。背景见 ``common/business_duckdb.py``。"""
from __future__ import annotations

import asyncio
import os
import threading
import time
from pathlib import Path

import duckdb
import pytest

from vangogh.admin.services import tables_svc
from vangogh.common import business_duckdb
from vangogh.common.business_duckdb import business_cursor
from vangogh.common.config import BusinessDuckdbCfg, get_config
from vangogh.common.errors import BackendSqlError, BusinessDbUnavailable, QueryTimeout
from vangogh.gateway.business_db import execute_select


def _make_db(path: Path, dt: int) -> None:
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE t AS SELECT ? AS dt", [dt])
    con.close()


def _swap(db_path: Path, dt: int) -> None:
    """模拟同步任务：写新文件，再 rename 覆盖。"""
    tmp = db_path.with_name("incoming.duckdb")
    _make_db(tmp, dt)
    os.replace(tmp, db_path)


@pytest.fixture
def biz_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "vangogh.duckdb"
    _make_db(db_path, 1)
    monkeypatch.setattr(
        get_config(),
        "business_duckdb",
        BusinessDuckdbCfg(database=str(db_path), query_timeout_ms=5000, row_limit=100),
    )
    yield db_path
    assert str(db_path) not in business_duckdb._current, "空闲后实例应已关闭"


def test_reads_new_file_after_swap_despite_leaked_connection(biz_db: Path):
    leaked = duckdb.connect(str(biz_db), read_only=True)  # 残留连接拖住 DuckDB 的按路径缓存
    try:
        assert asyncio.run(execute_select("SELECT dt FROM t"))[1] == [[1]]
        _swap(biz_db, 2)
        assert asyncio.run(execute_select("SELECT dt FROM t"))[1] == [[2]]
    finally:
        leaked.close()


def test_concurrent_queries_share_one_generation(biz_db: Path):
    path = str(biz_db)
    with business_cursor() as c1, business_cursor() as c2:
        gen = business_duckdb._current[path]
        assert gen.refs == 2
        assert c1.execute("SELECT dt FROM t").fetchall() == [(1,)]
        assert c2.execute("SELECT dt FROM t").fetchall() == [(1,)]
    assert gen.refs == 0
    with pytest.raises(duckdb.ConnectionException):
        gen.root.execute("SELECT 1")  # 已关闭


def test_retired_generation_closes_after_inflight_query(biz_db: Path):
    path = str(biz_db)
    entered, release = threading.Event(), threading.Event()
    seen: list = []

    def old_query() -> None:
        with business_cursor() as cur:
            seen.append(cur.execute("SELECT dt FROM t").fetchall())
            entered.set()
            release.wait(5)

    th = threading.Thread(target=old_query)
    th.start()
    assert entered.wait(5)
    old_gen = business_duckdb._current[path]

    _swap(biz_db, 2)
    with business_cursor() as cur:
        assert cur.execute("SELECT dt FROM t").fetchall() == [(2,)]
        assert business_duckdb._current[path] is not old_gen
        assert old_gen.refs == 1  # 旧代上的查询还在跑，未关闭

    release.set()
    th.join(5)
    assert seen == [[(1,)]]
    with pytest.raises(duckdb.ConnectionException):
        old_gen.root.execute("SELECT 1")  # 最后一个查询结束后已关闭


def test_catalog_qualified_name_still_works(biz_db: Path):
    assert asyncio.run(execute_select("SELECT dt FROM vangogh.main.t"))[1] == [[1]]


def test_admin_query_cannot_write(biz_db: Path):
    with pytest.raises(BackendSqlError):
        asyncio.run(tables_svc.run_business_query("CREATE TABLE t2 AS SELECT 1"))


def test_spill_dir_next_to_db_file(biz_db: Path):
    with business_cursor() as cur:
        (tmp_dir,) = cur.execute("SELECT current_setting('temp_directory')").fetchone()
    assert tmp_dir == str(biz_db) + ".tmp"


def test_reserved_file_stem_still_attaches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "main.duckdb"
    _make_db(db_path, 7)
    monkeypatch.setattr(
        get_config(), "business_duckdb", BusinessDuckdbCfg(database=str(db_path))
    )
    assert asyncio.run(execute_select("SELECT dt FROM t"))[1] == [[7]]


def test_bad_memory_limit_is_unavailable_not_sql_error(biz_db: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        get_config(),
        "business_duckdb",
        BusinessDuckdbCfg(database=str(biz_db), memory_limit="8 gigs"),
    )
    with pytest.raises(BusinessDbUnavailable):
        asyncio.run(execute_select("SELECT 1"))


def test_timeout_interrupts_query_and_releases_generation(
    biz_db: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        get_config(),
        "business_duckdb",
        BusinessDuckdbCfg(database=str(biz_db), query_timeout_ms=200),
    )
    started = time.monotonic()
    with pytest.raises(QueryTimeout):
        asyncio.run(execute_select("SELECT count(*) FROM range(100000000000) a"))
    # 被 interrupt 的查询线程很快结束、归还引用；不 interrupt 时会跑很久
    deadline = time.monotonic() + 5
    while str(biz_db) in business_duckdb._current and time.monotonic() < deadline:
        time.sleep(0.02)
    assert str(biz_db) not in business_duckdb._current
    assert time.monotonic() - started < 5


def test_missing_file_is_unavailable(biz_db: Path):
    biz_db.unlink()
    with pytest.raises(BusinessDbUnavailable):
        asyncio.run(execute_select("SELECT 1"))
