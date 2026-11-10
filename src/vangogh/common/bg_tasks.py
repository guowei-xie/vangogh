"""fire-and-forget asyncio 任务调度。

asyncio.create_task 的返回值若无人持有强引用，任务可能被 GC 中途取消；
这里用模块级集合持有到任务结束（done 后自动移除）。调用方负责保证
协程自身吞掉异常（本仓库的后台任务约定：失败只记日志，不影响主路径）。
"""
from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any

_TASKS: set[asyncio.Task] = set()


def spawn(coro: Coroutine[Any, Any, Any]) -> None:
    task = asyncio.create_task(coro)
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
