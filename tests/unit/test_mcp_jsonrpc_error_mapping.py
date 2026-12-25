"""MCP JSON-RPC transport 的工具层异常归一化测试。

历史 bug：`_handle_tools_call` 的兜底只有 `except Exception → InternalError`，
导致 SQLAlchemy 平台库异常（schema drift / 连接异常）被吞成不透明的
`INTERNAL_ERROR`，运维要从 trace_id 翻服务端日志才能拿到表名 / 列名。本测试
锁定中间多兜的一层 `except SQLAlchemyError → PlatformDbError`，保证：

1. SQLAlchemyError 被映射成 PLATFORM_DB_ERROR，并尽力把 Unknown column 暴露成
   details.suspected_drift_column。
2. VangoghError 仍然走自己的分支（保留具体 error code），不被新分支吃掉。
3. 任意非 SQLAlchemy 异常（RuntimeError 等）仍然落到 InternalError 兜底。
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy.exc import InvalidRequestError, OperationalError

from vangogh.common.auth import TokenCtx
from vangogh.common.errors import VangoghError
from vangogh.gateway.mcp_handlers import TOOL_REGISTRY
from vangogh.gateway.mcp_jsonrpc import _handle_tools_call
from vangogh.gateway.registry import ToolDef


class _EmptyReq(BaseModel):
    """空请求体；测试工具不消费任何参数。"""


def _make_request() -> Any:
    """伪造最小 Request：需要 .state.trace_id 与 .headers（工具埋点取 User-Agent）。"""
    return SimpleNamespace(
        state=SimpleNamespace(trace_id="trace-test"),
        headers={"user-agent": "pytest"},
    )


def _make_ctx() -> TokenCtx:
    return TokenCtx(
        token_id=1,
        token_hash="hash",
        user_label="tester",
        role_pack_ids=frozenset(),
    )


async def _call_with_handler(monkeypatch: pytest.MonkeyPatch, handler) -> dict[str, Any]:
    """把假 handler 挂进 TOOL_REGISTRY，调一次 _handle_tools_call，返回响应 result。"""
    tool_name = "test_fake_tool"
    fake = ToolDef(
        name=tool_name,
        description="fake",
        req_model=_EmptyReq,
        handler=handler,
    )
    monkeypatch.setitem(TOOL_REGISTRY, tool_name, fake)
    resp = await _handle_tools_call(
        request=_make_request(),
        req_id=1,
        params={"name": tool_name, "arguments": {}},
        ctx=_make_ctx(),
        session=None,
        modern=False,
    )
    body = json.loads(resp.body)
    return body["result"]


def _extract_error(result: dict[str, Any]) -> dict[str, Any]:
    assert result["isError"] is True, result
    text = result["content"][0]["text"]
    return json.loads(text)["error"]


@pytest.mark.asyncio
async def test_handler_raises_sqlalchemy_error_maps_to_platform_db_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def handler(_session, _ctx, _req):  # type: ignore[no-untyped-def]
        raise OperationalError(
            "SELECT * FROM vangogh_tables_meta",
            {},
            Exception("Unknown column 'owner' in 'field list'"),
        )

    result = await _call_with_handler(monkeypatch, handler)
    err = _extract_error(result)
    assert err["code"] == "PLATFORM_DB_ERROR"
    details = err["details"]
    assert details["suspected_drift_column"] == "owner"
    assert "Unknown column" in details["engine_message_excerpt"]


@pytest.mark.asyncio
async def test_handler_raises_vangogh_error_still_returns_specific_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def handler(_session, _ctx, _req):  # type: ignore[no-untyped-def]
        raise VangoghError("SPECIFIC_CODE", "boom", 400)

    result = await _call_with_handler(monkeypatch, handler)
    err = _extract_error(result)
    # VangoghError 优先于 SQLAlchemyError 命中，code 不能被吃掉
    assert err["code"] == "SPECIFIC_CODE"


@pytest.mark.asyncio
async def test_handler_raises_arbitrary_exception_still_falls_to_internal_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def handler(_session, _ctx, _req):  # type: ignore[no-untyped-def]
        raise RuntimeError("something else")

    result = await _call_with_handler(monkeypatch, handler)
    err = _extract_error(result)
    assert err["code"] == "INTERNAL_ERROR"


@pytest.mark.asyncio
async def test_non_dbapi_sqlalchemy_error_falls_to_internal_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # InvalidRequestError 是 ORM 用法错误（如 detached instance），不是平台库
    # drift；必须走 InternalError 而非 PlatformDbError，避免把代码 bug 报成 503。
    async def handler(_session, _ctx, _req):  # type: ignore[no-untyped-def]
        raise InvalidRequestError("Detached instance is not bound")

    result = await _call_with_handler(monkeypatch, handler)
    err = _extract_error(result)
    assert err["code"] == "INTERNAL_ERROR"
