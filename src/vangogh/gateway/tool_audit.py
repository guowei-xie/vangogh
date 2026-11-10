"""工具调用埋点：两条 transport 共用的 handler 包装。

REST（`POST /mcp/v1/{tool}`）与 MCP JSON-RPC（`tools/call`）都从同一个
``TOOL_REGISTRY`` 派生，但此前只有 run_query / run_template_sql /
submit_feedback 三个 handler 自己写审计——会话启动必打的 list_role_packs /
get_role_pack / get_system_agent 一条记录都没有，导致运营分析里的「访问用户」
只能等同于「取数用户」。

本模块把 handler 调用统一收口到 ``invoke_tool``，在两个入口各包一层即可覆盖
全部工具。``ToolDef.self_audited`` 为真的工具在这里**跳过**——它们的 handler
已经写了更完整的记录（带 tables / rows_returned / payload_hash），重复写会让
调用量、成功率、耗时口径全部翻倍。
"""
from __future__ import annotations

import time
from typing import Any

from pydantic import BaseModel
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.auth import TokenCtx
from vangogh.common.config import get_config
from vangogh.common.errors import VangoghError, InternalError, PlatformDbError
from vangogh.common.logging import get_logger
from vangogh.gateway.audit import write_audit
from vangogh.gateway.registry import ToolDef

log = get_logger(__name__)

# 从异常类取错误码而不是抄字面量：错误码分布图按 err_code 分组，字面量与类
# 不同步时会凭空多出一个孤儿分类。构造一次即可（消息内容用不到，随便给一个
# 非空占位——PlatformDbError 会去解析它），之后只读 .code。
_PLATFORM_DB_CODE = PlatformDbError("-").code
_INTERNAL_CODE = InternalError().code


async def invoke_tool(
    session: AsyncSession,
    ctx: TokenCtx,
    td: ToolDef,
    req: BaseModel,
    *,
    transport: str,
) -> Any:
    """调用 ``td.handler`` 并落一条审计；异常原样重抛，不改变任何响应行为。

    审计写入失败绝不能影响业务响应——埋点是旁路能力，出问题只记日志。
    """
    if td.self_audited or not get_config().audit.log_all_tools:
        return await td.handler(session, ctx, req)

    start = time.monotonic()
    ok, err_code = True, None
    try:
        return await td.handler(session, ctx, req)
    except VangoghError as e:
        ok, err_code = False, e.code
        raise
    except DBAPIError:
        # 与 transport 层的兜底分类保持一致（见 mcp_jsonrpc._handle_tools_call），
        # 否则平台库 drift 在审计里会被记成不透明的 INTERNAL_ERROR。
        ok, err_code = False, _PLATFORM_DB_CODE
        raise
    except Exception:
        ok, err_code = False, _INTERNAL_CODE
        raise
    finally:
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
                details={"transport": transport},
            )
        except Exception as e:  # noqa: BLE001
            # handler 已经失败并 rollback 的场景下写审计也会失败，放弃本条。
            try:
                await session.rollback()
            except Exception:  # noqa: BLE001
                pass
            log.warning("tool_audit_write_failed", tool=td.name, err=str(e))
