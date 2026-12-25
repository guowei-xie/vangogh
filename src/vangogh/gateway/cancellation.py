"""工具调用的取消：客户端断开连接，或旧版客户端发来 ``notifications/cancelled``。

MCP 2026-07-28 规定：HTTP 上客户端断开连接就等于取消该请求，服务端应停止工作。
以前网关不管这些，用户按了停止，业务库上的查询照样跑到 30 秒超时。

做法：把工具调用放进一个子任务里跑，主协程每隔 ``POLL_S`` 秒看一眼连接是否已断开，
断开就取消子任务。``business_store.run_select`` 收到取消会中断引擎里的查询，远程数据源的
httpx 请求被取消时自然中断。

旧版客户端（2025-11-25 及以前）不靠断线表达取消，而是另发一条 ``notifications/cancelled``。
为此按 ``(token_hash, requestId)`` 登记正在执行的任务。登记表只在本进程内有效：网关多
worker 部署时，取消通知可能落到另一个进程上，那样就不生效，属于尽力而为。
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable
from typing import Any, TypeVar

from fastapi import Request

T = TypeVar("T")

POLL_S = 0.5

_inflight: dict[tuple[str, str], asyncio.Task] = {}


class ClientGoneError(Exception):
    """客户端已断开连接，调用已取消。"""


class RequestCancelledError(Exception):
    """客户端用 notifications/cancelled 取消了这次调用。"""


def inflight_key(token_hash: str, request_id: Any) -> tuple[str, str]:
    # JSON-RPC id 可以是数字或字符串，1 和 "1" 是两个不同的 id
    return token_hash, json.dumps(request_id, sort_keys=True, default=str)


def cancel_inflight(key: tuple[str, str]) -> bool:
    task = _inflight.get(key)
    if task is None or task.done():
        return False
    task.cancel()
    return True


async def run_watched(
    request: Request,
    work: Awaitable[T],
    *,
    key: tuple[str, str] | None = None,
) -> T:
    """执行 ``work``，客户端断开或被取消时取消它。

    断开时抛 ``ClientGoneError``；被 notifications/cancelled 取消时抛 ``RequestCancelledError``。
    两种情况都会先等子任务收尾（让它有机会终止数据库上的查询、写审计）再返回。
    """
    task = asyncio.ensure_future(work)
    if key is not None:
        _inflight[key] = task
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=POLL_S)
            if done:
                if task.cancelled():
                    raise RequestCancelledError()
                return task.result()
            if await request.is_disconnected():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise ClientGoneError()
    except asyncio.CancelledError:
        # 外层（服务器关闭等）取消了我们：把子任务一并取消，并等它收尾（KILL QUERY、写审计）
        # 再退出，免得它在请求的数据库会话关掉之后才去用。shield 让这次等待不被再次取消打断。
        task.cancel()
        await asyncio.shield(asyncio.gather(task, return_exceptions=True))
        raise
    finally:
        if key is not None and _inflight.get(key) is task:
            del _inflight[key]
