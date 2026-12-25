"""网关侧的本地业务库执行入口。

引擎选择、连接、超时、只读保护与错误翻译都在 ``common/business_store.py`` 及其引擎模块里，
gateway 与 admin 共用同一份实现；本模块只保留网关侧的 ``(cols, rows)`` 签名。
"""
from __future__ import annotations

from typing import Any

from vangogh.common import business_store


async def execute_select(sql: str) -> tuple[list[str], list[list[Any]]]:
    """执行已过 sql_guard 的 SQL（已注入 LIMIT）。

    异常一律是可枚举的 VangoghError：超时 → QueryTimeout、表/列缺失 →
    BackendTableMissing / BackendColumnMissing、连接问题 → BusinessDbUnavailable、
    其余引擎报错 → BackendSqlError。
    """
    cols, rows, _truncated = await business_store.run_select(sql)
    return cols, rows
