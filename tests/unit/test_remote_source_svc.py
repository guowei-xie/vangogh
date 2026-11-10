"""remote_source_svc：列映射、同步 upsert 语义（sensitivity/masked 不被覆盖）、
同名冲突跳过、结构 diff。远端交互全部 monkeypatch，不发真实请求。"""
from __future__ import annotations

import asyncio

from vangogh.admin.services import remote_source_svc
from vangogh.common.config import AppConfig, DataSourceCfg
from vangogh.common.errors import DataNotReady, DataSourceUnavailable, RateLimited
from vangogh.common.models import AuditLog, TablesMeta
from tests.unit.fake_db import FakeResult, FakeSession, FakeSessionFactory


def _meta_row(name, columns, source_code=None, sensitivity="internal") -> TablesMeta:
    return TablesMeta(
        name=name,
        schema_name=None,
        sensitivity=sensitivity,
        columns_json=columns,
        source_code=source_code,
    )


_REMOTE_SCHEMA = {
    "name": "fact_order_cost",
    "description": "订单成本宽表",
    "columns": [
        {"name": "order_no", "type": "VARCHAR", "label": "订单号", "description": "主键"},
        {"name": "phone", "type": "VARCHAR", "label": "手机号", "description": ""},
        {
            "name": "c_1",
            "type": "DECIMAL(18,4)",
            "label": "基薪",
            "description": "基薪分摊",
            "cost_side": "operations",
        },
    ],
}


def _patch_remote(monkeypatch, tables=None, schema=_REMOTE_SCHEMA):
    async def fake_tables(code):
        return tables if tables is not None else [{"name": "fact_order_cost"}]

    async def fake_schema(code, name):
        return schema

    monkeypatch.setattr(remote_source_svc, "fetch_remote_tables", fake_tables)
    monkeypatch.setattr(remote_source_svc, "fetch_remote_table_schema", fake_schema)


# ---------------- 列映射 ----------------


def test_map_remote_columns_full_mapping():
    cols = remote_source_svc._map_remote_columns(_REMOTE_SCHEMA["columns"], None)
    by_name = {c["name"]: c for c in cols}
    assert by_name["order_no"]["cn_name"] == "订单号"
    assert by_name["order_no"]["semantic"] == "主键"
    assert by_name["order_no"]["masked"] is False
    assert by_name["order_no"]["nullable"] is True
    assert by_name["c_1"]["cost_side"] == "operations"
    assert "cost_side" not in by_name["order_no"]


def test_map_remote_columns_preserves_local_masked():
    existing = [{"name": "phone", "masked": True}, {"name": "order_no"}]
    cols = remote_source_svc._map_remote_columns(_REMOTE_SCHEMA["columns"], existing)
    by_name = {c["name"]: c for c in cols}
    assert by_name["phone"]["masked"] is True  # 本地治理标记不被同步冲掉
    assert by_name["order_no"]["masked"] is False


# ---------------- sync ----------------


def test_sync_creates_new_table(monkeypatch):
    _patch_remote(monkeypatch)
    session = FakeSession([FakeResult()])  # 本地无同名行
    out = asyncio.run(remote_source_svc.sync_tables(session, "example"))  # type: ignore[arg-type]
    assert out["conflicts"] == [] and out["not_found"] == []
    (up,) = out["upserted"]
    assert up["name"] == "fact_order_cost"
    assert set(up["columns_added"]) == {"order_no", "phone", "c_1"}
    (row,) = session.added
    assert isinstance(row, TablesMeta)
    assert row.source_code == "example"
    assert row.sensitivity == "internal"
    assert row.description == "订单成本宽表"
    assert row.last_synced_at is not None


def test_sync_updates_own_table_without_touching_sensitivity(monkeypatch):
    _patch_remote(monkeypatch)
    existing = _meta_row(
        "fact_order_cost",
        [{"name": "order_no"}, {"name": "phone", "masked": True}, {"name": "c_gone"}],
        source_code="example",
        sensitivity="sensitive",
    )
    session = FakeSession([FakeResult([existing])])
    out = asyncio.run(remote_source_svc.sync_tables(session, "example"))  # type: ignore[arg-type]
    (up,) = out["upserted"]
    assert up["columns_added"] == ["c_1"]
    assert up["columns_removed"] == ["c_gone"]
    assert existing.sensitivity == "sensitive"  # 本地治理值不被覆盖
    by_name = {c["name"]: c for c in existing.columns_json}
    assert by_name["phone"]["masked"] is True  # 列级 masked 保留
    assert session.added == []  # 更新而非新建


def test_sync_conflict_skipped(monkeypatch):
    _patch_remote(monkeypatch)
    local_same_name = _meta_row("fact_order_cost", [{"name": "id"}], source_code=None)
    session = FakeSession([FakeResult([local_same_name])])
    out = asyncio.run(remote_source_svc.sync_tables(session, "example"))  # type: ignore[arg-type]
    assert out["upserted"] == []
    assert out["conflicts"] == [{"name": "fact_order_cost", "conflict_with": "local"}]
    assert local_same_name.columns_json == [{"name": "id"}]  # 绝不覆盖


def test_sync_subset_reports_not_found(monkeypatch):
    _patch_remote(monkeypatch)
    session = FakeSession([FakeResult()])
    out = asyncio.run(
        remote_source_svc.sync_tables(session, "example", ["fact_order_cost", "nope"])  # type: ignore[arg-type]
    )
    assert out["not_found"] == ["nope"]
    assert [u["name"] for u in out["upserted"]] == ["fact_order_cost"]


def test_sync_skips_not_ready_table(monkeypatch):
    # 远端已列出但底表未建成（远端新开放表等下一次整跑）：跳过并报 not_ready，其余表照常同步
    _patch_remote(monkeypatch, tables=[{"name": "fact_order_cost"}, {"name": "cfg_new"}])

    async def fake_schema(code, name):
        if name == "cfg_new":
            raise DataNotReady(code)
        return _REMOTE_SCHEMA

    monkeypatch.setattr(remote_source_svc, "fetch_remote_table_schema", fake_schema)
    session = FakeSession([FakeResult()])
    out = asyncio.run(remote_source_svc.sync_tables(session, "example"))  # type: ignore[arg-type]
    assert out["not_ready"] == ["cfg_new"]
    assert [u["name"] for u in out["upserted"]] == ["fact_order_cost"]
    assert [r.name for r in session.added] == ["fact_order_cost"]


def test_sync_retries_after_rate_limited(monkeypatch):
    # 远端限流（如 5 次/秒）：按 retry_after 等待后重取，不让整批同步失败
    _patch_remote(monkeypatch)
    calls = {"n": 0}
    slept: list[float] = []

    async def flaky_schema(code, name):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RateLimited(retry_after=30)
        return _REMOTE_SCHEMA

    async def fake_sleep(sec):
        slept.append(sec)

    monkeypatch.setattr(remote_source_svc, "fetch_remote_table_schema", flaky_schema)
    monkeypatch.setattr(remote_source_svc.asyncio, "sleep", fake_sleep)
    session = FakeSession([FakeResult()])
    out = asyncio.run(remote_source_svc.sync_tables(session, "example"))  # type: ignore[arg-type]
    assert [u["name"] for u in out["upserted"]] == ["fact_order_cost"]
    assert slept == [remote_source_svc._RATE_LIMIT_MAX_WAIT_SEC]  # 等待封顶


def test_sync_rate_limited_gives_up_after_retries(monkeypatch):
    _patch_remote(monkeypatch)

    async def always_limited(code, name):
        raise RateLimited(retry_after=1)

    async def fake_sleep(sec):
        pass

    monkeypatch.setattr(remote_source_svc, "fetch_remote_table_schema", always_limited)
    monkeypatch.setattr(remote_source_svc.asyncio, "sleep", fake_sleep)
    session = FakeSession([FakeResult()])
    try:
        asyncio.run(remote_source_svc.sync_tables(session, "example"))  # type: ignore[arg-type]
    except RateLimited:
        pass
    else:
        raise AssertionError("持续限流应上抛")


# ---------------- diff ----------------


def test_diff_tables_statuses(monkeypatch):
    _patch_remote(
        monkeypatch,
        tables=[
            {"name": "fact_order_cost", "description": "订单成本宽表", "row_count": 10},
            {"name": "fact_new", "description": "新表", "row_count": None},
            {"name": "t_taken", "description": "被本地占名", "row_count": 1},
        ],
    )
    synced_row = _meta_row(
        "fact_order_cost",
        [{"name": "order_no"}, {"name": "phone"}],  # 远端多出 c_1 → drifted
        source_code="example",
    )
    local_row = _meta_row("t_taken", [{"name": "id"}], source_code=None)
    gone_row = _meta_row("fact_gone", [{"name": "x"}], source_code="example")
    # 远端同名表 + 本源存量表一次 or_ 查询取回
    session = FakeSession([FakeResult([synced_row, local_row, gone_row])])
    out = asyncio.run(remote_source_svc.diff_tables(session, "example"))  # type: ignore[arg-type]
    by_name = {t["name"]: t for t in out["tables"]}
    assert by_name["fact_new"]["status"] == "new"
    assert by_name["t_taken"]["status"] == "conflict"
    assert by_name["t_taken"]["conflict_with"] == "local"
    assert by_name["fact_order_cost"]["status"] == "drifted"
    assert by_name["fact_order_cost"]["columns_added"] == ["c_1"]
    assert out["local_only"] == ["fact_gone"]


def test_diff_tables_not_ready(monkeypatch):
    # 已登记表远端暂时 DATA_NOT_READY：标 not_ready，不拖垮整页对比
    _patch_remote(monkeypatch, tables=[{"name": "cfg_x", "row_count": None}])

    async def not_ready(code, name):
        raise DataNotReady(code)

    monkeypatch.setattr(remote_source_svc, "fetch_remote_table_schema", not_ready)
    row = _meta_row("cfg_x", [{"name": "id"}], source_code="example")
    session = FakeSession([FakeResult([row])])
    out = asyncio.run(remote_source_svc.diff_tables(session, "example"))  # type: ignore[arg-type]
    assert out["tables"][0]["status"] == "not_ready"


# ---------------- auto sync ----------------


def _patch_factory(monkeypatch, session):
    monkeypatch.setattr(
        remote_source_svc, "get_session_factory", lambda: FakeSessionFactory(session)
    )


def test_auto_sync_only_registered_tables(monkeypatch):
    # 远端多一张未登记的 fact_new：自动同步不得把它拉进来
    _patch_remote(
        monkeypatch, tables=[{"name": "fact_order_cost"}, {"name": "fact_new"}]
    )
    existing = _meta_row(
        "fact_order_cost",
        [{"name": "order_no"}, {"name": "phone", "masked": True}],
        source_code="example",
    )
    session = FakeSession(
        [FakeResult(["fact_order_cost"]), FakeResult([existing])]
    )
    _patch_factory(monkeypatch, session)
    out = asyncio.run(remote_source_svc.auto_sync_source("example"))
    assert out is not None
    (up,) = out["upserted"]
    assert up["name"] == "fact_order_cost"
    assert up["columns_added"] == ["c_1"]  # 远端新增的列落地
    by_name = {c["name"]: c for c in existing.columns_json}
    assert by_name["c_1"]["cn_name"] == "基薪"
    assert by_name["phone"]["masked"] is True  # 本地治理标记保留
    tables_added = [r for r in session.added if isinstance(r, TablesMeta)]
    assert tables_added == []  # 未登记的远端表不自动接入
    (audit,) = [r for r in session.added if isinstance(r, AuditLog)]
    assert audit.tool == "admin.data_source.auto_sync" and audit.ok == 1
    assert audit.details["actor"] == "system:auto_sync"
    assert audit.details["drifted"][0]["columns_added"] == ["c_1"]
    assert session.committed
    # 已下线的表不参与定时重同步
    assert "enabled IS true" in str(session.statements[0].whereclause)


def test_auto_sync_skips_when_nothing_registered(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("不应访问远端")

    monkeypatch.setattr(remote_source_svc, "fetch_remote_tables", boom)
    session = FakeSession([FakeResult([])])
    _patch_factory(monkeypatch, session)
    assert asyncio.run(remote_source_svc.auto_sync_source("example")) is None
    assert session.added == [] and not session.committed


def test_auto_sync_remote_failure_audited_not_raised(monkeypatch):
    async def down(code):
        raise DataSourceUnavailable(code, "connect timeout")

    monkeypatch.setattr(remote_source_svc, "fetch_remote_tables", down)
    session = FakeSession([FakeResult(["fact_order_cost"])])
    _patch_factory(monkeypatch, session)
    assert asyncio.run(remote_source_svc.auto_sync_source("example")) is None
    assert session.rolled_back
    (audit,) = session.added
    assert isinstance(audit, AuditLog)
    assert audit.ok == 0 and audit.err_code == DataSourceUnavailable("x", "").code


# ---------------- list_sources ----------------


def test_list_sources_never_leaks_key(monkeypatch):
    cfg = AppConfig(
        data_sources={
            "example": DataSourceCfg(
                enabled=True,
                base_url="https://data-api.example.com/data-api/v1",
                api_key="rk_secret_value",
            ),
            "empty": DataSourceCfg(),
        }
    )
    monkeypatch.setattr(remote_source_svc, "get_config", lambda: cfg)
    session = FakeSession([FakeResult([("example", 2)])])
    out = asyncio.run(remote_source_svc.list_sources(session))  # type: ignore[arg-type]
    by_code = {s["code"]: s for s in out}
    assert by_code["example"]["api_key_configured"] is True
    assert by_code["example"]["synced_tables"] == 2
    assert by_code["empty"]["api_key_configured"] is False
    assert "rk_secret_value" not in repr(out)  # key 永不出现在任何响应


# ---------------- 已下线表 ----------------


def test_sync_skips_archived_table(monkeypatch):
    """同步不得把已下线的表复活：不改列、不刷时间，进 skipped_archived。"""
    _patch_remote(monkeypatch)
    existing = _meta_row("fact_order_cost", [{"name": "order_no"}], source_code="example")
    existing.enabled = False
    session = FakeSession([FakeResult([existing])])
    out = asyncio.run(remote_source_svc.sync_tables(session, "example"))  # type: ignore[arg-type]
    assert out["upserted"] == []
    assert out["skipped_archived"] == ["fact_order_cost"]
    assert existing.enabled is False
    assert existing.columns_json == [{"name": "order_no"}]


def test_diff_tables_archived(monkeypatch):
    """远端仍在的已下线表标 archived；远端已删的已下线表不再进 local_only。"""
    _patch_remote(monkeypatch, tables=[{"name": "fact_order_cost", "row_count": 1}])
    kept = _meta_row("fact_order_cost", [{"name": "order_no"}], source_code="example")
    kept.enabled = False
    gone_archived = _meta_row("fact_old", [{"name": "x"}], source_code="example")
    gone_archived.enabled = False
    gone_live = _meta_row("fact_gone", [{"name": "x"}], source_code="example")
    session = FakeSession([FakeResult([kept, gone_archived, gone_live])])
    out = asyncio.run(remote_source_svc.diff_tables(session, "example"))  # type: ignore[arg-type]
    assert out["tables"][0]["status"] == "archived"
    assert out["local_only"] == ["fact_gone"]
