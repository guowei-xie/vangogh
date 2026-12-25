"""remote_source：远程数据源配置解析、错误映射、响应大小防护、结果解析。

CROSS_SOURCE_JOIN 属路由层语义，用例在 test_query_service_routing.py。"""
from __future__ import annotations

import json

import httpx
import pytest

from tests.httpx_stub import install_httpx_transport
from vangogh.common.config import AppConfig, DataSourceCfg
from vangogh.common.errors import (
    BackendSqlError,
    DataNotReady,
    DataSourceAuthFailed,
    DataSourceUnavailable,
    QueryTimeout,
    RateLimited,
    RemoteQueryRejected,
    ResultTooLarge,
)
from vangogh.gateway import remote_source


def _cfg(**overrides) -> AppConfig:
    ds = DataSourceCfg(
        enabled=True,
        base_url="https://data-api.example.com/data-api/v1",
        api_key="rk_test",
        **overrides,
    )
    return AppConfig(data_sources={"example": ds})


def _install(monkeypatch, handler, cfg: AppConfig | None = None) -> None:
    monkeypatch.setattr(remote_source, "get_config", lambda: cfg or _cfg())
    install_httpx_transport(monkeypatch, remote_source, httpx.MockTransport(handler))


def _err_response(status: int, code: str, message: str = "boom") -> httpx.Response:
    return httpx.Response(
        status,
        json={"error": {"code": code, "message": message}, "request_id": "req-1"},
    )


# ---------------- 成功路径 ----------------


async def test_execute_remote_select_parses_full_payload(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path.endswith("/query")
        assert request.headers["Authorization"] == "Bearer rk_test"
        assert json.loads(request.content) == {"sql": "SELECT 1 LIMIT 10"}
        return httpx.Response(
            200,
            json={
                "columns": ["a"],
                "rows": [["1.0000"]],
                "row_count": 1,
                "elapsed_ms": 42,
                "auto_limit_applied": True,
                "auto_limit_truncated": False,
                "effective_limit": 1000,
                "meta": {"as_of": "2026-09-01T00:00:00", "stale_months": ["2026-08"]},
                "request_id": "req-9",
            },
        )

    _install(monkeypatch, handler)
    r = await remote_source.execute_remote_select("example", "SELECT 1 LIMIT 10")
    assert r.columns == ["a"]
    assert r.rows == [["1.0000"]]
    assert r.remote_elapsed_ms == 42
    assert r.effective_limit == 1000
    assert r.meta["stale_months"] == ["2026-08"]
    assert r.request_id == "req-9"


async def test_fetch_me_and_tables(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/me"):
            return httpx.Response(200, json={"app_code": "vangogh"})
        if request.url.path.endswith("/tables/fact_order_cost"):
            return httpx.Response(200, json={"name": "fact_order_cost", "columns": []})
        return httpx.Response(200, json={"tables": [{"name": "fact_order_cost"}]})

    _install(monkeypatch, handler)
    assert (await remote_source.fetch_me("example"))["app_code"] == "vangogh"
    assert (await remote_source.fetch_remote_tables("example"))[0]["name"] == "fact_order_cost"
    schema = await remote_source.fetch_remote_table_schema("example", "fact_order_cost")
    assert schema["name"] == "fact_order_cost"


# ---------------- 配置 fail-closed ----------------


async def test_unknown_source_fails_closed(monkeypatch):
    monkeypatch.setattr(remote_source, "get_config", lambda: AppConfig())
    with pytest.raises(DataSourceUnavailable, match="没有对应的"):
        await remote_source.execute_remote_select("example", "SELECT 1")


async def test_disabled_source_fails_closed(monkeypatch):
    cfg = AppConfig(
        data_sources={
            "example": DataSourceCfg(enabled=False, base_url="https://x", api_key="k")
        }
    )
    monkeypatch.setattr(remote_source, "get_config", lambda: cfg)
    with pytest.raises(DataSourceUnavailable, match="禁用"):
        await remote_source.execute_remote_select("example", "SELECT 1")


async def test_missing_api_key_fails_closed(monkeypatch):
    cfg = AppConfig(
        data_sources={
            "example": DataSourceCfg(enabled=True, base_url="https://x", api_key="")
        }
    )
    monkeypatch.setattr(remote_source, "get_config", lambda: cfg)
    with pytest.raises(DataSourceUnavailable, match="api_key"):
        await remote_source.fetch_me("example")


async def test_api_key_file_missing_fails_closed(monkeypatch, tmp_path):
    cfg = AppConfig(
        data_sources={
            "example": DataSourceCfg(
                enabled=True,
                base_url="https://x",
                api_key="fallback-should-not-be-used",
                api_key_file=str(tmp_path / "nope.key"),
            )
        }
    )
    monkeypatch.setattr(remote_source, "get_config", lambda: cfg)
    with pytest.raises(DataSourceUnavailable, match="api_key_file"):
        await remote_source.fetch_me("example")


# ---------------- 错误映射 ----------------


@pytest.mark.parametrize(
    "status,remote_code,exc,http_status",
    [
        (401, "API_KEY_INVALID", DataSourceAuthFailed, 502),
        (403, "DATA_APP_DISABLED", DataSourceAuthFailed, 502),
        (400, "SQL_PARSE_FAILED", RemoteQueryRejected, 400),
        (403, "FORBIDDEN_STMT", RemoteQueryRejected, 400),
        (403, "FORBIDDEN_FUNC", RemoteQueryRejected, 400),
        (403, "FORBIDDEN_TABLE", RemoteQueryRejected, 400),
        (403, "FORBIDDEN_COLUMN", RemoteQueryRejected, 400),
        (400, "BACKEND_SQL_ERROR", BackendSqlError, 400),
        (503, "DATA_NOT_READY", DataNotReady, 503),
        (504, "QUERY_TIMEOUT", QueryTimeout, 504),
        (500, "SOME_FUTURE_CODE", DataSourceUnavailable, 503),
    ],
)
async def test_remote_error_mapping(monkeypatch, status, remote_code, exc, http_status):
    _install(monkeypatch, lambda req: _err_response(status, remote_code))
    with pytest.raises(exc) as ei:
        await remote_source.execute_remote_select("example", "SELECT 1")
    assert ei.value.http_status == http_status
    assert ei.value.data_source_key == "http.example"


async def test_rate_limited_carries_retry_after(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            headers={"Retry-After": "7"},
            json={"error": {"code": "RATE_LIMITED", "message": "slow down"}},
        )

    _install(monkeypatch, handler)
    with pytest.raises(RateLimited) as ei:
        await remote_source.execute_remote_select("example", "SELECT 1")
    assert ei.value.retry_after == 7


async def test_rejected_carries_remote_context(monkeypatch):
    _install(
        monkeypatch,
        lambda req: _err_response(403, "FORBIDDEN_COLUMN", "col c_9 denied"),
    )
    with pytest.raises(RemoteQueryRejected) as ei:
        await remote_source.execute_remote_select("example", "SELECT c_9 FROM t")
    d = ei.value.details
    assert d["remote_code"] == "FORBIDDEN_COLUMN"
    assert "c_9" in d["remote_message"]
    assert d["remote_request_id"] == "req-1"


async def test_bare_404_means_gate_closed(monkeypatch):
    _install(monkeypatch, lambda req: httpx.Response(404, text="not found"))
    with pytest.raises(DataSourceUnavailable, match="未开闸"):
        await remote_source.execute_remote_select("example", "SELECT 1")


async def test_non_json_success_response(monkeypatch):
    _install(monkeypatch, lambda req: httpx.Response(200, text="<html>oops</html>"))
    with pytest.raises(DataSourceUnavailable, match="不可解析"):
        await remote_source.execute_remote_select("example", "SELECT 1")


async def test_network_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    _install(monkeypatch, handler)
    with pytest.raises(DataSourceUnavailable, match="网络请求失败"):
        await remote_source.execute_remote_select("example", "SELECT 1")


async def test_local_timeout(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    _install(monkeypatch, handler)
    with pytest.raises(DataSourceUnavailable, match="ReadTimeout"):
        await remote_source.execute_remote_select("example", "SELECT 1")


# ---------------- 响应大小防护 ----------------


async def test_content_length_over_limit(monkeypatch):
    cfg = _cfg(max_response_mb=1)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Length": str(2 * 1024 * 1024)},
            json={"columns": [], "rows": []},
        )

    _install(monkeypatch, handler, cfg)
    with pytest.raises(ResultTooLarge) as exc:
        await remote_source.execute_remote_select("example", "SELECT 1")
    assert "上限" in exc.value.message and exc.value.to_dict()["fix_by"] == "model"


async def test_streamed_body_over_limit(monkeypatch):
    cfg = _cfg(max_response_mb=1)
    big = b'{"columns": ["' + b"x" * (2 * 1024 * 1024) + b'"]}'

    class _Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield big

    def handler(request: httpx.Request) -> httpx.Response:
        # 用流式响应体（无 content-length 头），逼流式累计防线兜底
        return httpx.Response(200, stream=_Stream())

    _install(monkeypatch, handler, cfg)
    with pytest.raises(ResultTooLarge) as exc:
        await remote_source.execute_remote_select("example", "SELECT 1")
    assert "上限" in exc.value.message and exc.value.to_dict()["fix_by"] == "model"
