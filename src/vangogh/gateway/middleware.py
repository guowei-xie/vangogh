"""Transport-shared middleware：trace_id 注入 / 错误归一化 / 限流头。

设计要点：
- trace_id 由 middleware 生成并挂在 request.state，避免每个 handler 自己生成。
- VangoghError 通过 to_dict 自动把 trace_id/stage/data_source_key 写到 details。
- 限流：RateLimited 异常携带 retry_after，由 exception handler 翻译成 Retry-After / X-RateLimit-Remaining 响应头。
- 纯 ASGI 中间件，不用 BaseHTTPMiddleware：后者会接管 receive 通道，工具调用期间就
  检测不到客户端断开（见 cancellation）。
- MCP 路由（/mcp/v1 及其下）检查 Origin：没带的放行（命令行客户端都不带），带了但不在
  ``[server] allowed_origins`` 里的回 403（MCP 规范的强制项，防浏览器页面借用户身份调用）。
  401 补 ``WWW-Authenticate: Bearer``。
- REST 路由（`POST /mcp/v1/{tool}`）与 MCP JSON-RPC 路由（`POST /mcp/v1`）共用这一套，
  确保两条 transport 的可观测性体验一致。
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from vangogh.common.config import get_config

TRACE_HEADER = "X-Vangogh-Trace-Id"
"""所有响应都会带上这个头，便于服务端日志/客户端日志对齐。"""


def _new_trace_id() -> str:
    return uuid.uuid4().hex[:16]


MCP_PATH_PREFIX = "/mcp/v1"
WWW_AUTHENTICATE = 'Bearer realm="vangogh"'


def is_mcp_path(path: str) -> bool:
    return path == MCP_PATH_PREFIX or path.startswith(MCP_PATH_PREFIX + "/")


def origin_allowed(origin: str | None) -> bool:
    if origin is None:
        return True
    allowed = {o.rstrip("/") for o in get_config().server.allowed_origins}
    return origin.rstrip("/") in allowed


class ObservabilityMiddleware:
    """为每个请求分配 trace_id 并注入响应头；MCP 路由先做 Origin 检查。

    业务错误（VangoghError）的 trace_id 由 exception handler 通过 request.state 读取后
    填到响应体的 details.trace_id；这里只保底把 header 设上，便于客户端在 5xx 无 body
    或 body 解析失败时也能拿到 trace_id。
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        trace_id = headers.get(TRACE_HEADER) or _new_trace_id()
        scope.setdefault("state", {})["trace_id"] = trace_id
        path = scope.get("path", "")

        if is_mcp_path(path) and not origin_allowed(headers.get("origin")):
            await _send_forbidden_origin(send, trace_id, rest=path != MCP_PATH_PREFIX)
            return

        async def send_with_trace(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[TRACE_HEADER] = trace_id
            await send(message)

        await self.app(scope, receive, send_with_trace)


async def _send_forbidden_origin(send: Send, trace_id: str, *, rest: bool) -> None:
    msg = "请求来源（Origin）不在允许名单内"
    if rest:
        body: dict[str, Any] = {"error": {
            "code": "ORIGIN_FORBIDDEN", "message": msg, "details": {"trace_id": trace_id},
        }}
    else:
        body = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": msg}}
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": 403,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(raw)).encode()),
            (TRACE_HEADER.lower().encode(), trace_id.encode()),
        ],
    })
    await send({"type": "http.response.body", "body": raw})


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
    if sc == 401 and is_mcp_path(request.url.path):
        headers["WWW-Authenticate"] = WWW_AUTHENTICATE
    return JSONResponse(body, status_code=sc, headers=headers)


def ensure_trace_header(request: Request, response: Response) -> Response:
    """在已经构造好的 JSONResponse 上补 trace_id header（用于 200/4xx 等成功路径）。"""
    tid = trace_id_of(request)
    response.headers[TRACE_HEADER] = tid
    return response
