"""工具调用埋点：两条 transport 共用的 handler 包装。

REST（`POST /mcp/v1/{tool}`）与 MCP JSON-RPC（`tools/call`）都从同一个
``TOOL_REGISTRY`` 派生，但此前只有 run_query / run_template_sql /
submit_feedback 三个 handler 自己写审计——会话启动必打的 list_role_packs /
get_role_pack / get_system_agent 一条记录都没有，导致运营分析里的「访问用户」
只能等同于「取数用户」。

本模块把工具调用统一收口：两个入口都调 ``execute_tool``（限流 → 参数校验 → 带取消
执行 → 异常归一成 ``VangoghError``），各自只负责把结果包成 REST 或 JSON-RPC 的响应。
审计在其中的 ``invoke_tool`` 里写。``ToolDef.self_audited`` 为真的工具在这里**跳过**——它们的 handler
已经写了更完整的记录（带 tables / rows_returned / payload_hash），重复写会让
调用量、成功率、耗时口径全部翻倍。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import structlog
from fastapi import Request
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.auth import TokenCtx
from vangogh.common.config import get_config
from vangogh.common.errors import InternalError, PlatformDbError, VangoghError
from vangogh.common.logging import get_logger
from vangogh.gateway.audit import write_audit
from vangogh.gateway.cancellation import run_watched
from vangogh.gateway.middleware import trace_id_of
from vangogh.gateway.rate_limit import check_rate
from vangogh.gateway.registry import ToolDef, bad_request

log = get_logger(__name__)

#: 调用被客户端取消（断开连接或 notifications/cancelled）
CANCELLED_CODE = "CANCELLED"


async def execute_tool(
    request: Request,
    session: AsyncSession,
    ctx: TokenCtx,
    td: ToolDef,
    arguments: dict[str, Any],
    *,
    key: tuple[str, str] | None = None,
) -> Any:
    """两条通道共用的工具执行流程：限流 → 参数校验 → 带取消执行。

    失败一律以 ``VangoghError`` 抛出（参数错误、业务错误、平台库错误、未预期异常都已归一）；
    客户端断开或取消时抛 ``cancellation`` 里的两个异常。调用方只负责包装响应。
    """
    with structlog.contextvars.bound_contextvars(tool=td.name, trace_id=trace_id_of(request)):
        # 只数工具调用；discover / 握手 / tools/list / ping / 通知不计（见 rate_limit.check_rate）
        check_rate(ctx.token_hash, hits_backend=td.hits_backend)
        try:
            req = td.req_model.model_validate(arguments)
        except ValidationError as e:
            raise bad_request(td, e) from None
        start = time.monotonic()
        try:
            result = await run_watched(request, invoke_tool(session, ctx, td, req), key=key)
        except VangoghError as e:
            log.warning("tool_err", code=e.code, msg=e.message)
            raise
        log.info(
            "tool_ok",
            role=getattr(req, "role_code", None),
            latency_ms=int((time.monotonic() - start) * 1000),
        )
        return result


async def invoke_tool(
    session: AsyncSession,
    ctx: TokenCtx,
    td: ToolDef,
    req: BaseModel,
) -> Any:
    """调用 ``td.handler`` 并落一条审计；非 ``VangoghError`` 的异常在这里归一后抛出。

    - 驱动级异常（``DBAPIError``：连接 / 超时 / 结构漂移）→ ``PLATFORM_DB_ERROR``。其它
      SQLAlchemyError 通常是 ORM 用法错误，和别的未预期异常一样 → ``INTERNAL_ERROR``。
    - 未预期异常的细节只进日志，响应用稳定的兜底文案，不把 SQL 片段 / 内部表名泄漏出去。

    审计写入失败绝不能影响业务响应——埋点是旁路能力，出问题只记日志。
    调用被取消（客户端断开、notifications/cancelled）时记 ``CANCELLED``；自己写审计的
    工具这时还没来得及写，所以也由这里补一条。通道等来源信息由 request_meta 带进审计。
    """
    audit_all = get_config().audit.log_all_tools
    start = time.monotonic()
    ok, err_code = True, None
    try:
        return await td.handler(session, ctx, req)
    except asyncio.CancelledError:
        ok, err_code = False, CANCELLED_CODE
        raise
    except VangoghError as e:
        ok, err_code = False, e.code
        raise
    except DBAPIError as e:
        log.exception("tool_platform_db_exc", err=str(e))
        err = PlatformDbError(str(e))
        ok, err_code = False, err.code
        raise err from e
    except Exception as e:  # noqa: BLE001
        log.exception("tool_exc", err=str(e))
        err = InternalError()
        ok, err_code = False, err.code
        raise err from e
    finally:
        cancelled = err_code == CANCELLED_CODE
        if audit_all and (cancelled or not td.self_audited):
            await _write(session, ctx, td, req, ok, err_code, start)


async def _write(session, ctx, td, req, ok, err_code, start) -> None:
    try:
        await write_audit(
            session,
            token_hash=ctx.token_hash,
            # 元数据类工具不解析 role_pack_id（要多一次查询）；分析层统一按
            # role_code 聚合，两者都存在的取数行也走同一列，口径一致。
            role_pack_id=None,
            role_code=getattr(req, "role_code", None),
            tool=td.name,
            payload=None,
            tables=None,
            ok=ok,
            err_code=err_code,
            latency_ms=int((time.monotonic() - start) * 1000),
        )
    except Exception as e:  # noqa: BLE001
        # handler 已经失败并 rollback 的场景下写审计也会失败，放弃本条。
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001
            pass
        log.warning("tool_audit_write_failed", tool=td.name, err=str(e))
