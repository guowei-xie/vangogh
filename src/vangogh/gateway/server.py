"""MCP 网关 FastAPI 入口。

提供两条 transport，共享同一个 TOOL_REGISTRY：

1. REST 路由（shell 脚本 / curl / CI 友好）：
       POST {gatewayUrl}/mcp/v1/<tool_name>
       Authorization: Bearer <token>
       Content-Type: application/json

2. MCP Streamable HTTP 路由（Claude Code 等 MCP 客户端）：
       POST {gatewayUrl}/mcp/v1
       Authorization: Bearer <token>
       Content-Type: application/json
       Body: JSON-RPC 2.0 envelope（server/discover / initialize / tools/list / tools/call / ping）

观测性：每个请求自动分配 trace_id，写入 X-Vangogh-Trace-Id 响应头；
错误体 details.trace_id 也带上，便于客户端日志与服务端日志对齐。
"""
from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common import business_store
from vangogh.common.auth import authenticate, extract_bearer
from vangogh.common.config import get_config
from vangogh.common.db import get_session
from vangogh.common.errors import TokenInvalid, VangoghError
from vangogh.common.logging import get_logger, setup_logging
from vangogh.gateway.cancellation import ClientGoneError
from vangogh.gateway.mcp_handlers import TOOL_REGISTRY
from vangogh.gateway.mcp_jsonrpc import dispatch_jsonrpc
from vangogh.gateway.middleware import (
    ObservabilityMiddleware,
    error_response,
    trace_id_of,
)
from vangogh.gateway.request_meta import client_label, set_request_meta
from vangogh.gateway.tool_audit import execute_tool


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    cfg = get_config()
    setup_logging(cfg.logging.level)
    yield
    await business_store.close_pools()


app = FastAPI(title="vangogh MCP Gateway", version="0.1.0", lifespan=_lifespan)
app.add_middleware(ObservabilityMiddleware)
log = get_logger("gateway")

_download_dir = Path(get_config().server.static_dir) / "download"
if _download_dir.is_dir():
    app.mount("/download", StaticFiles(directory=str(_download_dir)), name="download")

# 对外 SQL 取数服务（/api/v1，数据应用通道）：默认关闭，路由不挂载即 404。
# MCP 路由自行解析 body，不受下方 RequestValidationError handler 影响。
if get_config().external_api.enabled:
    from vangogh.gateway.external_api.routes import router as external_api_router

    app.include_router(external_api_router)


@app.exception_handler(RequestValidationError)
async def _validation_handler(_req: Request, exc: RequestValidationError):
    """统一 422 响应结构为 {error:{code, message, details}}，与 VangoghError 错误体对齐。"""
    return JSONResponse(
        {
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "请求参数校验失败",
                "details": {"errors": exc.errors()},
            }
        },
        status_code=422,
    )


async def _auth_dep(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
):
    """FastAPI 依赖项：鉴权，作为所有工具路由的前置守卫。返回 (ctx, session)。

    限流不在这里做：它只数**工具调用**（见 rate_limit.check_rate），握手、取工具清单、
    心跳和通知不计，所以要等知道调的是哪个工具之后再判断。
    """
    raw = extract_bearer(authorization)
    ctx = await authenticate(session, raw)
    return ctx, session


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/mcp/v1")
async def mcp_jsonrpc(request: Request, auth=Depends(_auth_dep)) -> Any:
    """MCP Streamable HTTP transport 入口。"""
    ctx, session = auth
    return await dispatch_jsonrpc(request, ctx, session)


@app.post("/mcp/v1/{tool}")
async def call_tool(tool: str, request: Request, auth=Depends(_auth_dep)) -> Any:
    """REST transport 入口；按工具名查注册表并调用对应 handler。

    错误分三层处理：
      1. 请求格式/校验错误 → 400（在 handler 调用前）
      2. VangoghError 业务异常 → 对应 http_status（含 403/404/429 等）
      3. 未预期异常 → 500，日志中记录堆栈（归一在 tool_audit.execute_tool 里做，与 MCP 通道同一口径）
    所有错误响应自动带 trace_id；429 自动带 Retry-After / X-RateLimit-Remaining。
    """
    ctx, session = auth
    set_request_meta(transport="rest", client=client_label(request))
    td = TOOL_REGISTRY.get(tool)
    if td is None:
        return error_response(
            request,
            VangoghError("TOOL_NOT_FOUND", f"工具 {tool} 不存在", 404),
        )
    try:
        body_raw = await request.body()
        payload = json.loads(body_raw) if body_raw else {}
    except json.JSONDecodeError:
        payload = None
    if not isinstance(payload, dict):
        return error_response(request, VangoghError("BAD_REQUEST", "无效 JSON", 400))
    try:
        return await execute_tool(request, session, ctx, td, payload)
    except ClientGoneError:
        log.info("tool_client_gone", tool=tool, trace_id=trace_id_of(request))
        return Response(status_code=499)
    except VangoghError as e:
        return error_response(request, e)


@app.exception_handler(TokenInvalid)
async def _token_invalid_handler(req: Request, exc: TokenInvalid):
    return error_response(req, exc)


@app.exception_handler(VangoghError)
async def _vangogh_handler(req: Request, exc: VangoghError):
    return error_response(req, exc)


def run() -> None:
    import uvicorn

    cfg = get_config()
    uvicorn.run(
        "vangogh.gateway.server:app",
        host=cfg.server.host,
        port=cfg.server.port,
        reload=False,
    )
