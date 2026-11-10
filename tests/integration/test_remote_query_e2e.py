"""远程数据源端到端：进程内 fake 远端（真 ASGI + JSON 序列化）× 共享取数管道。

与单测的区别：remote_source 的 HTTP 层走 httpx.ASGITransport 打到一个按
docs/remote-source-protocol.md 契约实现的 fake FastAPI 应用——请求头、错误体、
Retry-After 头、meta 透传都过真实的序列化/反序列化，而不是 MockTransport
手拼的 Response。数据库仍用 FakeSession（无需真库）。
"""
from __future__ import annotations

import asyncio

import httpx
import pytest
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from vangogh.admin.services import remote_source_svc
from vangogh.common.config import AppConfig, DataSourceCfg
from vangogh.common.errors import DataSourceAuthFailed, RateLimited
from vangogh.common.models import AuditLog, TablesMeta
from vangogh.common.sql_guard import RoleACL
from vangogh.gateway import remote_source
from vangogh.gateway.query_service import QueryActor, run_guarded_select
from tests.httpx_stub import install_httpx_transport
from tests.unit.fake_db import FakeResult, FakeSession, FakeSessionFactory

# ---------------- fake 远端（契约见 docs/remote-source-protocol.md）----------------

fake_remote = FastAPI()
_VALID_KEY = "rk_e2e_test_key"
_STATE = {"rate_limited": False}
# fact_order_cost 的已启用成本列；用例往里加 c_N 模拟 远端新增类别
_COST_COLS: list[dict] = []


def _check_auth(authorization: str | None) -> None:
    if authorization != f"Bearer {_VALID_KEY}":
        raise HTTPException(
            401,
            detail={"error": {"code": "API_KEY_INVALID", "message": "invalid"}},
        )


@fake_remote.exception_handler(HTTPException)
async def _err(request: Request, exc: HTTPException):
    body = exc.detail if isinstance(exc.detail, dict) else {"error": {"code": "X"}}
    return JSONResponse(status_code=exc.status_code, content=body, headers=exc.headers)


@fake_remote.get("/data-api/v1/me")
async def me(authorization: str | None = Header(default=None)):
    _check_auth(authorization)
    return {
        "app_code": "vangogh",
        "name": "vangogh 数据平台",
        "key_prefix": "rk_e2e_test",
        "tables": ["fact_order_cost", "fact_cost_columns"],
        "rate_limit": {"per_second": 5, "per_minute": 60},
        "query_limits": {"default_limit": 1000, "max_rows": 10000, "timeout_ms": 30000},
    }


@fake_remote.post("/data-api/v1/query")
async def query(req: dict, authorization: str | None = Header(default=None)):
    _check_auth(authorization)
    if _STATE["rate_limited"]:
        raise HTTPException(
            429,
            detail={"error": {"code": "RATE_LIMITED", "message": "slow down"}},
            headers={"Retry-After": "3"},
        )
    assert "LIMIT" in req["sql"].upper()  # 本地注入的 LIMIT 必须随 SQL 到达
    return {
        "columns": ["perf_month", "cost_total"],
        "rows": [["2026-08", "1234.5678"]],
        "row_count": 1,
        "elapsed_ms": 5,
        "auto_limit_applied": False,
        "auto_limit_truncated": False,
        "effective_limit": 10000,
        "meta": {
            "as_of": "2026-09-01T02:00:00",
            "run_id": 12,
            "stale_months": ["2026-08"],
            "caveats": ["2026-08 已确认入库但尚未进底表"],
        },
        "request_id": "req-e2e-1",
    }


@fake_remote.get("/data-api/v1/tables")
async def tables(authorization: str | None = Header(default=None)):
    _check_auth(authorization)
    return {"tables": [{"name": "fact_order_cost", "description": "订单成本宽表"}]}


@fake_remote.get("/data-api/v1/tables/{name}")
async def table_schema(name: str, authorization: str | None = Header(default=None)):
    _check_auth(authorization)
    return {
        "name": name,
        "description": "订单成本宽表",
        "columns": [
            {"name": "order_no", "type": "VARCHAR", "label": "订单号", "description": "主键"},
            *_COST_COLS,
        ],
    }


# ---------------- 装配 ----------------


@pytest.fixture
def wired(monkeypatch):
    cfg = AppConfig(
        data_sources={
            "example": DataSourceCfg(
                enabled=True,
                base_url="http://fake-remote/data-api/v1",
                api_key=_VALID_KEY,
            )
        }
    )
    monkeypatch.setattr(remote_source, "get_config", lambda: cfg)
    install_httpx_transport(monkeypatch, remote_source, httpx.ASGITransport(app=fake_remote))
    _STATE["rate_limited"] = False
    _COST_COLS[:] = [
        {"name": "c_1", "type": "DECIMAL(18,4)", "label": "基薪", "description": "基薪分摊"}
    ]


_ACL = RoleACL(
    role_code="ecom-ops", allowed_tables={"fact_order_cost": ["*"]}, row_filters={}
)
_ACTOR = QueryActor(token_hash="th" * 32, role_pack_id=1, role_code="ecom-ops")


def _session() -> FakeSession:
    return FakeSession(
        [
            FakeResult(
                [
                    TablesMeta(
                        name="fact_order_cost",
                        schema_name=None,
                        sensitivity="internal",
                        columns_json=[{"name": "perf_month"}, {"name": "cost_total"}],
                        source_code="example",
                    )
                ]
            )
        ]
    )


# ---------------- 用例 ----------------


def test_remote_query_end_to_end(wired):
    session = _session()
    out = asyncio.run(
        run_guarded_select(
            session,  # type: ignore[arg-type]
            _ACTOR,
            _ACL,
            "SELECT perf_month, cost_total FROM fact_order_cost",
            "run_query",
        )
    )
    assert out["rows"] == [["2026-08", "1234.5678"]]  # DECIMAL 保持字符串口径
    assert out["source_meta"]["stale_months"] == ["2026-08"]
    assert out["source_meta"]["request_id"] == "req-e2e-1"
    (audit,) = [r for r in session.added if isinstance(r, AuditLog)]
    assert audit.details["data_source"]["remote_request_id"] == "req-e2e-1"


def test_remote_rate_limited_end_to_end(wired):
    _STATE["rate_limited"] = True
    session = _session()
    with pytest.raises(RateLimited) as ei:
        asyncio.run(
            run_guarded_select(
                session,  # type: ignore[arg-type]
                _ACTOR,
                _ACL,
                "SELECT perf_month FROM fact_order_cost",
                "run_query",
            )
        )
    assert ei.value.retry_after == 3  # Retry-After 头穿透真 HTTP 栈
    (audit,) = [r for r in session.added if isinstance(r, AuditLog)]
    assert audit.ok == 0 and audit.err_code == "RATE_LIMITED"


def test_remote_auth_failure_end_to_end(wired, monkeypatch):
    cfg = AppConfig(
        data_sources={
            "example": DataSourceCfg(
                enabled=True,
                base_url="http://fake-remote/data-api/v1",
                api_key="rk_wrong_key",
            )
        }
    )
    monkeypatch.setattr(remote_source, "get_config", lambda: cfg)
    with pytest.raises(DataSourceAuthFailed):
        asyncio.run(
            run_guarded_select(
                _session(),  # type: ignore[arg-type]
                _ACTOR,
                _ACL,
                "SELECT perf_month FROM fact_order_cost",
                "run_query",
            )
        )


def test_fetch_me_end_to_end(wired):
    me_resp = asyncio.run(remote_source.fetch_me("example"))
    assert me_resp["app_code"] == "vangogh"
    assert me_resp["rate_limit"]["per_second"] == 5


def test_auto_sync_picks_up_new_cost_column(wired, monkeypatch):
    """远端新增类别 c_99 后，下一轮自动同步即落进 tables_meta，无需人工。"""
    row = TablesMeta(
        name="fact_order_cost",
        schema_name=None,
        sensitivity="internal",
        columns_json=[],
        source_code="example",
    )

    def run_round():
        session = FakeSession([FakeResult(["fact_order_cost"]), FakeResult([row])])
        monkeypatch.setattr(
            remote_source_svc, "get_session_factory", lambda: FakeSessionFactory(session)
        )
        return asyncio.run(remote_source_svc.auto_sync_source("example"))

    first = run_round()
    assert first["upserted"][0]["columns_added"] == ["c_1", "order_no"]

    _COST_COLS.append(
        {"name": "c_99", "type": "DECIMAL(18,4)", "label": "新成本项", "description": "新口径"}
    )
    second = run_round()
    assert second["upserted"][0]["columns_added"] == ["c_99"]
    by_name = {c["name"]: c for c in row.columns_json}
    assert by_name["c_99"]["cn_name"] == "新成本项"
    assert by_name["c_99"]["semantic"] == "新口径"
