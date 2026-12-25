"""MCP Streamable HTTP transport（JSON-RPC 2.0）。

挂在 `POST /mcp/v1`（**不带** tool 路径），与 REST 路由 `POST /mcp/v1/{tool}` 并列。
两条 transport 共用 gateway/mcp_handlers.py 暴露的 TOOL_REGISTRY（其 ToolDef 类型定义
在 gateway/registry.py），避免任何 schema 漂移：
- REST 受众：shell 脚本（bootstrap.sh / doctor.sh / sync_pref）、CI、人肉 curl 调试
- MCP 受众：Claude Code / Codex 等 MCP-aware 客户端

**新旧两代协议同时支持**（规范允许服务端兼容两代客户端）：
- 新协议（2026-07-28，无状态）：没有握手，每个请求在 ``params._meta`` 里带协议版本，
  并带 ``MCP-Protocol-Version`` / ``Mcp-Method``（tools/call 还有 ``Mcp-Name``）请求头。
  客户端可先调 ``server/discover`` 问支持哪些版本。凡是 ``_meta`` 里带了协议版本的请求
  都按新协议处理：校验请求头，结果带 ``resultType``，未实现的方法回 HTTP 404。
- 旧协议（2025-11-25 及以前）：``initialize`` 握手后再发 tools/list、tools/call。
  不带新式 ``_meta`` 的请求都按旧协议处理，行为与以前一致。

支持的方法：server/discover、initialize、ping、tools/list、tools/call、notifications/*。

错误分两层：
- 协议层错误（解析失败、未知 method、未知工具、请求头不合规）→ JSON-RPC error 块
- 工具层错误（参数校验、业务异常、ACL 拒绝、限流）→ result.content + isError=True，
  result 文本里嵌入与 REST 一致的 `{ "error": {...} }` 结构
鉴权失败发生在进入本模块之前（server._auth_dep），返回 HTTP 401 和 REST 格式的错误体。

没有 id（或 id 为 null）的消息是通知，一律不执行：``notifications/*`` 回 202，其它方法回
400。旧版客户端的 ``notifications/cancelled`` 会取消对应的调用（见 cancellation）。
"""
from __future__ import annotations

import base64
import json
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from vangogh.common.auth import TokenCtx
from vangogh.common.errors import VangoghError
from vangogh.common.logging import get_logger
from vangogh.gateway.cancellation import (
    ClientGoneError,
    RequestCancelledError,
    cancel_inflight,
    inflight_key,
)
from vangogh.gateway.client_update import update_notice
from vangogh.gateway.instructions import server_instructions
from vangogh.gateway.mcp_handlers import TOOL_REGISTRY
from vangogh.gateway.middleware import trace_id_of
from vangogh.gateway.request_meta import client_label, set_request_meta
from vangogh.gateway.tool_audit import execute_tool

log = get_logger("mcp")

# 协议版本清单：只列实测验证过的版本（见 tests/integration/test_mcp_jsonrpc.py 与发版前的
# 客户端实测）。旧协议靠 initialize 协商：客户端请求的版本在清单内就原样回，不认识就回
# 旧协议里最新的版本，由客户端决定是否继续——不能回显未知版本，否则客户端会以为我们
# 支持一个其实没实现的版本。新协议每个请求自带版本，不在清单内回 400 / -32022。
LEGACY_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
MODERN_PROTOCOL_VERSIONS = ("2026-07-28",)
SUPPORTED_PROTOCOL_VERSIONS = LEGACY_PROTOCOL_VERSIONS + MODERN_PROTOCOL_VERSIONS
PROTOCOL_VERSION = LEGACY_PROTOCOL_VERSIONS[-1]
"""旧握手（initialize）协商不成时回的版本。"""

META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

# JSON-RPC 错误码（2026-07-28 规范新增的三个）
ERR_HEADER_MISMATCH = -32020
ERR_UNSUPPORTED_VERSION = -32022

#: server/discover 与 tools/list 的缓存提示：工具清单只随网关发版变化
CACHE_TTL_MS = 3_600_000
CACHE_SCOPE = "private"


def _server_version() -> str:
    try:
        return _pkg_version("vangogh")
    except PackageNotFoundError:  # 源码直跑、未安装时
        return "0"


SERVER_INFO = {"name": "vangogh", "version": _server_version()}


def _ok(req_id: Any, result: dict[str, Any], *, modern: bool = False) -> JSONResponse:
    if modern:
        # 新协议：每个结果都带 resultType；serverInfo 规范建议随结果返回
        result = {"resultType": "complete", **result}
        result.setdefault("_meta", {})[META_SERVER_INFO] = SERVER_INFO
    return JSONResponse(
        {"jsonrpc": "2.0", "id": req_id, "result": result},
        status_code=200,
    )


def _err(
    req_id: Any, code: int, message: str, data: Any = None, *, status: int = 200,
) -> JSONResponse:
    body: dict[str, Any] = {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": code, "message": message},
    }
    if data is not None:
        body["error"]["data"] = data
    return JSONResponse(body, status_code=status)


def _unsupported_version(req_id: Any, version: Any) -> JSONResponse:
    return _err(
        req_id, ERR_UNSUPPORTED_VERSION, "Unsupported protocol version",
        {"supported": list(SUPPORTED_PROTOCOL_VERSIONS), "requested": version},
        status=400,
    )


def _tool_error_result(request: Request, err: VangoghError) -> dict[str, Any]:
    """工具层错误：包成 result.content + isError=True，沿用 REST 的 error 体结构。"""
    err.trace_id = trace_id_of(request)
    text = json.dumps({"error": err.to_dict()}, ensure_ascii=False, default=str)
    return {"content": [{"type": "text", "text": text}], "isError": True}


def _tools_list_payload(*, modern: bool = False) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "tools": [
            {
                "name": td.name,
                "description": td.description,
                "inputSchema": td.input_schema(),
                **({"annotations": td.annotations.to_dict()} if td.annotations else {}),
            }
            for td in TOOL_REGISTRY.values()
            if td.model_visible
        ]
    }
    if modern:
        payload["ttlMs"] = CACHE_TTL_MS
        payload["cacheScope"] = CACHE_SCOPE
    return payload


def _discover_payload() -> dict[str, Any]:
    return {
        "supportedVersions": list(SUPPORTED_PROTOCOL_VERSIONS),
        "capabilities": {"tools": {}},
        "instructions": server_instructions(),
        "ttlMs": CACHE_TTL_MS,
        "cacheScope": CACHE_SCOPE,
        "_meta": {META_SERVER_INFO: SERVER_INFO},
    }


def _header(request: Request, name: str) -> str | None:
    """读请求头；新协议允许把非 ASCII 等值写成 ``=?base64?<b64>?=``，这里先解码。"""
    raw = request.headers.get(name)
    if raw is None:
        return None
    if raw.startswith("=?base64?") and raw.endswith("?="):
        try:
            return base64.b64decode(raw[len("=?base64?"):-2], validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return raw
    return raw


def _check_modern_headers(
    request: Request, req_id: Any, method: str, params: dict[str, Any], version: Any,
) -> JSONResponse | None:
    """新协议请求的请求头校验；不合规返回错误响应（HTTP 400），合规返回 None。"""
    header_version = _header(request, "mcp-protocol-version")
    if header_version is None:
        return _err(req_id, ERR_HEADER_MISMATCH, "缺少 MCP-Protocol-Version 请求头", status=400)
    if header_version != version:
        return _err(
            req_id, ERR_HEADER_MISMATCH,
            "MCP-Protocol-Version 请求头与 params._meta 里的协议版本不一致", status=400,
        )
    if version not in SUPPORTED_PROTOCOL_VERSIONS:
        return _unsupported_version(req_id, version)
    header_method = _header(request, "mcp-method")
    if header_method is not None and header_method != method:
        return _err(req_id, ERR_HEADER_MISMATCH, "Mcp-Method 请求头与 method 不一致", status=400)
    if method == "tools/call":
        header_name = _header(request, "mcp-name")
        if header_name is not None and header_name != params.get("name"):
            return _err(req_id, ERR_HEADER_MISMATCH, "Mcp-Name 请求头与工具名不一致", status=400)
    return None


async def _handle_tools_call(
    request: Request,
    req_id: Any,
    params: dict[str, Any],
    ctx: TokenCtx,
    session,
    *,
    modern: bool,
) -> Response:
    tool_name = params.get("name")
    arguments = params.get("arguments") or {}
    if not isinstance(tool_name, str):
        return _err(req_id, -32602, "Invalid params: name 必须是字符串")
    td = TOOL_REGISTRY.get(tool_name)
    if td is None or not td.model_visible:
        # 未知工具是协议错误（规范 server/tools）。脚本专用工具在 MCP 通道上按不存在处理，
        # 与 tools/list 的口径一致；可用的工具以 tools/list 为准。
        return _err(
            req_id, -32602,
            f"Unknown tool: {tool_name}。网关上没有这个工具，可用工具以最新的工具清单为准"
            "（客户端重新连接后会刷新）",
            {"tool": tool_name},
        )
    if not isinstance(arguments, dict):
        return _err(req_id, -32602, "Invalid params: arguments 必须是对象")
    # 客户端版本落后时的更新提示：放在结果前面的独立文本块里，原结果不动。
    # 先算好再执行工具，这样审计（在 execute_tool 里写）能带上 update_notice 标记。
    notice = _update_notice(request)
    try:
        result = await execute_tool(
            request, session, ctx, td, arguments, key=inflight_key(ctx.token_hash, req_id),
        )
    except ClientGoneError:
        log.info("mcp_tool_client_gone", tool=tool_name)
        return Response(status_code=499)
    except RequestCancelledError:
        log.info("mcp_tool_cancelled", tool=tool_name)
        return _err(req_id, -32800, "Request cancelled")
    except VangoghError as e:
        # 工具层错误（含限流）：模型能看到错误码、fix_by 和 retry_after，据此修正或稍后重试
        return _ok(req_id, _with_notice(_tool_error_result(request, e), notice), modern=modern)
    text = json.dumps(result, ensure_ascii=False, default=str)
    payload = {"content": [{"type": "text", "text": text}], "isError": False}
    return _ok(req_id, _with_notice(payload, notice), modern=modern)


def _update_notice(request: Request) -> str | None:
    """提示是旁路能力：算不出来就不提示，绝不能让工具调用失败。"""
    try:
        notice = update_notice(request)
    except Exception as e:  # noqa: BLE001
        log.warning("client_update_notice_failed", err=str(e))
        return None
    if notice:
        set_request_meta(update_notice=True)
    return notice


def _with_notice(payload: dict[str, Any], notice: str | None) -> dict[str, Any]:
    if notice:
        payload["content"] = [{"type": "text", "text": notice}, *payload["content"]]
    return payload


def _handle_notification(method: str, params: Any, ctx: TokenCtx) -> Response:
    """通知没有响应体（Streamable HTTP 规范：202 + 空体）。"""
    if method == "notifications/cancelled" and isinstance(params, dict):
        rid = params.get("requestId")
        if rid is not None and cancel_inflight(inflight_key(ctx.token_hash, rid)):
            log.info("mcp_cancel_notification", request_id=str(rid)[:64])
    return Response(status_code=202)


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
    params = body.get("params")
    if params is None:
        params = {}
    req_id = body.get("id")

    if not isinstance(method, str):
        return _err(req_id, -32600, "Invalid Request: method 必须是字符串")

    meta = params.get("_meta") if isinstance(params, dict) else None
    modern = isinstance(meta, dict) and META_VERSION in meta
    version = meta.get(META_VERSION) if modern else _header(request, "mcp-protocol-version")
    client_info = meta.get(META_CLIENT_INFO) if modern else None
    set_request_meta(
        transport="jsonrpc",
        client=client_label(request),
        protocol_version=str(version)[:32] if version else None,
        client_info=client_info if isinstance(client_info, dict) else None,
    )

    # ---- 通知：没有 id 的消息一律不执行 ----
    if req_id is None:
        if method.startswith("notifications/"):
            return _handle_notification(method, params, ctx)
        return _err(
            None, -32600,
            f"Invalid Request: {method} 是请求，必须带 id；没有 id 的消息按通知处理，不会执行",
            status=400,
        )

    if modern:
        bad = _check_modern_headers(request, req_id, method, params, version)
        if bad is not None:
            return bad
    elif version is not None and version not in SUPPORTED_PROTOCOL_VERSIONS:
        # 旧协议：握手后的请求带了不认识的版本头，按 2025-06-18 起的规范回 400
        return _unsupported_version(req_id, version)

    if method == "server/discover":
        # 不带新式 _meta 的探测（如客户端在决定用哪代协议前先问一声）也照样回答
        return _ok(req_id, _discover_payload(), modern=True)

    # ---- 旧协议握手 ----
    if method == "initialize":
        requested = params.get("protocolVersion") if isinstance(params, dict) else None
        negotiated = requested if requested in LEGACY_PROTOCOL_VERSIONS else PROTOCOL_VERSION
        set_request_meta(protocol_version=negotiated)
        ci = params.get("clientInfo") if isinstance(params, dict) else None
        log.info(
            "mcp_initialize",
            requested=str(requested)[:32], negotiated=negotiated,
            client_info=ci if isinstance(ci, dict) else None,
        )
        return _ok(req_id, {
            "protocolVersion": negotiated,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
            "instructions": server_instructions(),
        })

    if method == "ping":
        return _ok(req_id, {}, modern=modern)

    if method == "tools/list":
        return _ok(req_id, _tools_list_payload(modern=modern), modern=modern)

    if method == "tools/call":
        if not isinstance(params, dict):
            return _err(req_id, -32602, "Invalid params: 必须是对象")
        return await _handle_tools_call(request, req_id, params, ctx, session, modern=modern)

    # 新协议要求未实现的方法回 HTTP 404 + -32601（与旧版 HTTP+SSE 服务的 404 区分开）；
    # 旧协议保持以前的 200，不改旧客户端看到的行为。
    return _err(req_id, -32601, f"Method not found: {method}", status=404 if modern else 200)
