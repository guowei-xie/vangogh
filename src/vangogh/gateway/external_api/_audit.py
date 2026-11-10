"""对外链路（/api/v1）元数据接口的审计包装。

为什么单独写一份而不复用 ``gateway/tool_audit.invoke_tool``：那一份的入参是
``ToolDef`` + ``TokenCtx``（MCP 注册表的形状），对外链路是 FastAPI 路由 +
``ApiKeyCtx``，没有注册表可挂。共享的是**语义**而非代码——失败只记日志、
异常原样重抛、错误码从异常类取，三条都与 tool_audit 对齐。

取数接口（``/query``、``/templates/{code}/run``）不走这里：它们经由
``run_guarded_select`` 自审计，带着 tables / rows_returned / payload_hash 这些
只有执行层才知道的字段。同一次调用落两条会让调用量与成功率口径翻倍——
与 MCP 侧 ``ToolDef.self_audited`` 防的是同一件事。
"""
from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from vangogh.common.config import get_config
from vangogh.common.errors import VangoghError, InternalError, PlatformDbError
from vangogh.common.logging import get_logger
from vangogh.gateway.acl import app_role_code
from vangogh.gateway.audit import write_audit
from vangogh.gateway.external_api.auth import ApiKeyCtx

log = get_logger(__name__)

# 与 tool_audit 同源：错误码从异常类取，不抄字面量——错误码分布图按 err_code
# 分组，字面量与类不同步时会凭空多出一个孤儿分类。
_PLATFORM_DB_CODE = PlatformDbError("-").code
_INTERNAL_CODE = InternalError().code


class _Result:
    """让 with 块把返回值交回来，用于记 rows_returned。"""

    __slots__ = ("rows",)

    def __init__(self) -> None:
        self.rows: int | None = None


@asynccontextmanager
async def audit_api_call(
    session: AsyncSession,
    ctx: ApiKeyCtx,
    tool: str,
    *,
    extra: dict[str, Any] | None = None,
) -> AsyncIterator[_Result]:
    """给一个对外元数据接口落一条审计。

    用法::

        async with audit_api_call(session, ctx, "api.list_tables") as rec:
            tables = ...
            rec.rows = len(tables)
        return tables

    ``rec.rows`` 可以不设——``/me`` 这类没有"行数"概念的接口留空即可。
    """
    rec = _Result()
    if not get_config().audit.log_external_meta:
        # 关着的时候连计时都省掉，行为与这一层不存在时完全一致。
        yield rec
        return

    start = time.monotonic()
    ok, err_code = True, None
    try:
        yield rec
    except VangoghError as e:
        ok, err_code = False, e.code
        raise
    except DBAPIError:
        ok, err_code = False, _PLATFORM_DB_CODE
        raise
    except Exception:
        ok, err_code = False, _INTERNAL_CODE
        raise
    finally:
        try:
            await write_audit(
                session,
                token_hash=ctx.key_hash,
                # 对外链路不走角色包授权，role_pack_id 恒空；role_code 用
                # app:<code>，与取数行同列同格式，分析层因此不必分两套口径。
                role_pack_id=None,
                role_code=app_role_code(ctx.app_code),
                tool=tool,
                payload=None,
                tables=None,
                ok=ok,
                err_code=err_code,
                latency_ms=int((time.monotonic() - start) * 1000),
                rows_returned=rec.rows,
                details={**ctx.audit_details(), **(extra or {})},
                data_app_id=ctx.app_id,
            )
        except Exception as e:  # noqa: BLE001
            # 埋点是旁路能力：写审计失败绝不能改变业务响应。handler 已失败并
            # rollback 的场景下这里也会失败，放弃本条即可。
            try:
                await session.rollback()
            except Exception:  # noqa: BLE001
                pass
            log.warning("external_api_audit_failed", tool=tool, error=str(e))
