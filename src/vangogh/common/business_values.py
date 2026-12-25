"""业务库驱动返回值的归一化（DuckDB / MySQL 两种引擎共用）。

两种驱动都会把 SUM / AVG 等结果返回成 ``Decimal``：MCP 通道 ``json.dumps(default=str)``
会把它变成字符串、REST 通道变成 float，同一个数两种类型。这里统一：整值转 int，其余转 float。
"""
from __future__ import annotations

import datetime as _dt
from decimal import Decimal
from typing import Any


def normalize_value(v: Any) -> Any:
    """驱动返回值 → JSON 友好且两条通道（MCP / REST）一致的值。"""
    if isinstance(v, Decimal):
        if v.is_finite() and v == v.to_integral_value():
            return int(v)  # 大整数也转 int：转 float 会在 2**53 以上丢精度
        return float(v)
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", errors="replace")
    if isinstance(v, _dt.timedelta):  # TIME / INTERVAL 列
        return str(v)
    return v


_NEEDS_NORMALIZE = (Decimal, bytes, bytearray, _dt.timedelta)


def normalize_rows(raw_rows: list[Any]) -> list[list[Any]]:
    """按首个非 NULL 值探测需要归一化的列，只对这些列逐值调用 :func:`normalize_value`。

    一列的驱动返回类型固定（NULL 除外），所以首个非 NULL 值决定该列是否要转换；
    全是普通值的结果集（多数查询）只做一次 ``list(r)``，不逐格调函数。
    """
    if not raw_rows:
        return []
    width = len(raw_rows[0])
    hot: list[int] = []
    for i in range(width):
        sample = next((r[i] for r in raw_rows if r[i] is not None), None)
        if isinstance(sample, _NEEDS_NORMALIZE):
            hot.append(i)
    if not hot:
        return [list(r) for r in raw_rows]
    out = []
    for r in raw_rows:
        row = list(r)
        for i in hot:
            row[i] = normalize_value(row[i])
        out.append(row)
    return out
