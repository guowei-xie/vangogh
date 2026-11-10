"""Transport-shared middleware：trace_id 注入 / 错误归一化 / 限流头。

设计要点：
- trace_id 由 middleware 生成并挂在 request.state，避免每个 handler 自己生成。
- VangoghError 通过 to_dict 自动把 trace_id/stage/data_source_key 写到 details。
- 限流：RateLimited 异常携带 retry_after，由 exception handler 翻译成 Retry-After / X-RateLimit-Remaining 响应头。
- REST 路由（`POST /mcp/v1/{tool}`）与 MCP JSON-RPC 路由（`POST /mcp/v1`）共用这一套，
  确保两条 transport 的可观测性体验一致。
"""
from __future__ import annotations

import uuid
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.middleware.base import BaseHTTPMiddleware

TRACE_HEADER = "X-Vangogh-Trace-Id"
"""所有响应都会带上这个头，便于服务端日志/客户端日志对齐。"""


def _new_trace_id() -> str:
    return uuid.uuid4().hex[:16]


class ObservabilityMiddleware(BaseHTTPMiddleware):
    """为每个请求分配 trace_id，并把它注入响应头。

    业务错误（VangoghError）的 trace_id 由 exception handler 通过 request.state 读取后
    填到响应体的 details.trace_id；这里只保底把 header 设上，便于客户端在 5xx 无 body
    或 body 解析失败时也能拿到 trace_id。
    """

    async def dispatch(self, request: Request, call_next):
        trace_id = request.headers.get(TRACE_HEADER) or _new_trace_id()
        request.state.trace_id = trace_id
        response = await call_next(request)
        response.headers[TRACE_HEADER] = trace_id
        return response


def trace_id_of(request: Request) -> str:
    """从 request.state 取当前 trace_id；中间件未启用时兜底生成一个。"""
    tid = getattr(request.state, "trace_id", None)
    if not tid:
        tid = _new_trace_id()
        request.state.trace_id = tid
    return tid


def error_response(
    request: Request,
    err: Any,
    *,
    status_code: int | None = None,
) -> JSONResponse:
    """把 VangoghError（或带 to_dict 的对象）渲染成统一格式的错误响应。

    自动注入 trace_id；429 自动加 Retry-After + X-RateLimit-Remaining 响应头。
    """
    tid = trace_id_of(request)
    # VangoghError dataclass 字段直接赋值即可
    if hasattr(err, "trace_id"):
        err.trace_id = tid
    body = {"error": err.to_dict()}
    sc = status_code if status_code is not None else getattr(err, "http_status", 500)
    headers: dict[str, str] = {TRACE_HEADER: tid}
    retry_after = getattr(err, "retry_after", None)
    if sc == 429 and retry_after:
        headers["Retry-After"] = str(int(retry_after))
        headers["X-RateLimit-Remaining"] = "0"
    return JSONResponse(body, status_code=sc, headers=headers)


def ensure_trace_header(request: Request, response: Response) -> Response:
    """在已经构造好的 JSONResponse 上补 trace_id header（用于 200/4xx 等成功路径）。"""
    tid = trace_id_of(request)
    response.headers[TRACE_HEADER] = tid
    return response
