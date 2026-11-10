"""MCP Streamable HTTP transport（JSON-RPC 2.0）。

挂在 `POST /mcp/v1`（**不带** tool 路径），与 REST 路由 `POST /mcp/v1/{tool}` 并列。
两条 transport 共用 gateway/mcp_handlers.py 暴露的 TOOL_REGISTRY（其 ToolDef 类型定义
在 gateway/registry.py），避免任何 schema 漂移：
- REST 受众：shell 脚本（bootstrap.sh / doctor.md）、CI、人肉 curl 调试
- MCP 受众：Claude Code / Codex 等 MCP-aware 客户端

支持的 JSON-RPC 方法：
- initialize / notifications/initialized
- ping
- tools/list
- tools/call

错误分两层：
- 协议层错误（解析失败、未知 method、bad params）→ 返回 JSON-RPC error 块
- 工具层错误（业务异常、ACL 拒绝、限流）→ 返回 result.content + isError=True，
  result 文本里嵌入与 REST 一致的 `{ "error": {...} }` 结构
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError

from vangogh.common.auth import TokenCtx
from vangogh.common.errors import VangoghError, InternalError, PlatformDbError
from vangogh.common.logging import get_logger
from vangogh.gateway.mcp_handlers import TOOL_REGISTRY
from vangogh.gateway.middleware import trace_id_of
from vangogh.gateway.tool_audit import invoke_tool

log = get_logger("mcp")

# MCP 协议版本：客户端在 initialize 里发布它支持的版本，server 选自己也支持的版本回。
# 我们用 2024-11-05（Claude Code 当前版本支持）作为缺省值。
PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "vangogh", "version": "0.1.0"}


def _ok(req_id: Any, result: dict[str, Any]) -> JSONResponse:
    return JSONResponse(
        {"jsonrpc": "2.0", "id": req_id, "result": result},
        status_code=200,
    )


def _err(req_id: Any, code: int, message: str, data: Any = None) -> JSONResponse:
    body: dict[str, Any] = {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": code, "message": message},
    }
    if data is not None:
        body["error"]["data"] = data
    return JSONResponse(body, status_code=200)


def _tool_error_result(request: Request, err: VangoghError) -> dict[str, Any]:
    """工具层错误：包成 result.content + isError=True，沿用 REST 的 error 体结构。"""
    err.trace_id = trace_id_of(request)
    text = json.dumps({"error": err.to_dict()}, ensure_ascii=False, default=str)
    return {"content": [{"type": "text", "text": text}], "isError": True}


def _tools_list_payload() -> dict[str, Any]:
    return {
        "tools": [
            {
                "name": td.name,
                "description": td.description,
                "inputSchema": td.input_schema(),
            }
            for td in TOOL_REGISTRY.values()
        ]
    }


async def _handle_tools_call(
    request: Request,
    req_id: Any,
    params: dict[str, Any],
    ctx: TokenCtx,
    session,
) -> JSONResponse:
    tool_name = params.get("name")
    arguments = params.get("arguments") or {}
    if not isinstance(tool_name, str):
        return _err(req_id, -32602, "Invalid params: name 必须是字符串")
    td = TOOL_REGISTRY.get(tool_name)
    if td is None:
        return _ok(req_id, _tool_error_result(request, VangoghError(
            "TOOL_NOT_FOUND", f"工具 {tool_name} 不存在", 404,
        )))
    if not isinstance(arguments, dict):
        return _err(req_id, -32602, "Invalid params: arguments 必须是对象")

    try:
        req_obj = td.req_model.model_validate(arguments)
    except ValidationError as e:
        err = VangoghError(
            "BAD_REQUEST",
            "请求体校验失败",
            400,
            {
                "errors": [
                    {"loc": list(x["loc"]), "msg": x["msg"], "type": x["type"]}
                    for x in e.errors()
                ]
            },
        )
        return _ok(req_id, _tool_error_result(request, err))

    try:
        result = await invoke_tool(session, ctx, td, req_obj, transport="jsonrpc")
        text = json.dumps(result, ensure_ascii=False, default=str)
        return _ok(req_id, {
            "content": [{"type": "text", "text": text}],
            "isError": False,
        })
    except VangoghError as e:
        log.warning("mcp_tool_err", tool=tool_name, code=e.code, msg=e.message)
        return _ok(req_id, _tool_error_result(request, e))
    except DBAPIError as e:
        # 只兜驱动级异常（OperationalError / ProgrammingError / IntegrityError），
        # 这些是真正的平台库 drift / 连接 / 超时信号；其它 SQLAlchemyError
        # （StatementError / InvalidRequestError 等）通常是 ORM 用法错误，应继续
        # 走 InternalError，避免把代码 bug 也当成"平台库不可用"。
        log.exception("mcp_tool_platform_db_exc", tool=tool_name, err=str(e))
        return _ok(req_id, _tool_error_result(request, PlatformDbError(str(e))))
    except Exception as e:  # noqa: BLE001
        log.exception("mcp_tool_exc", tool=tool_name, err=str(e))
        return _ok(req_id, _tool_error_result(request, InternalError()))


async def dispatch_jsonrpc(
    request: Request,
    ctx: TokenCtx,
    session,
) -> Response:
    """处理一条 JSON-RPC 2.0 请求。鉴权由调用方完成。"""
    try:
        raw = await request.body()
        body = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return _err(None, -32700, "Parse error")

    if isinstance(body, list):
        # 批量请求：暂不支持（Streamable HTTP 规范允许返回 JSON-RPC error）
        return _err(None, -32600, "Invalid Request: batch 请求暂未支持")
    if not isinstance(body, dict):
        return _err(None, -32600, "Invalid Request")

    if body.get("jsonrpc") != "2.0":
        return _err(body.get("id"), -32600, "Invalid Request: jsonrpc 必须为 2.0")
    method = body.get("method")
    params = body.get("params") or {}
    req_id = body.get("id")  # 通知（notification）时为 None

    if not isinstance(method, str):
        return _err(req_id, -32600, "Invalid Request: method 必须是字符串")

    # ---- 通知：无响应体 ----
    if method.startswith("notifications/"):
        # 客户端 initialized 通知；Streamable HTTP 规范要求服务端返回 202 + 空体
        return Response(status_code=202)

    # ---- 协议握手 ----
    if method == "initialize":
        # 复用客户端的 protocolVersion（若它能 parse），否则用我们的 PROTOCOL_VERSION
        client_version = (
            params.get("protocolVersion") if isinstance(params, dict) else None
        ) or PROTOCOL_VERSION
        return _ok(req_id, {
            "protocolVersion": client_version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
        })

    if method == "ping":
        return _ok(req_id, {})

    if method == "tools/list":
        return _ok(req_id, _tools_list_payload())

    if method == "tools/call":
        if not isinstance(params, dict):
            return _err(req_id, -32602, "Invalid params: 必须是对象")
        return await _handle_tools_call(request, req_id, params, ctx, session)

    return _err(req_id, -32601, f"Method not found: {method}")
