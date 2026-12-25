"""指标计算的小工具：求和、比率、环比、格式归一。

纯函数（``_ok_sum`` / ``_slow_sum`` 返回 SQLAlchemy 表达式但不执行），与
window.py 一样可以脱离 DB 测试。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import Integer, case, func

from vangogh.common.models import AuditLog

# 超过这个耗时算「慢调用」。用它替代 P95——MySQL 8.0 没有 PERCENTILE_CONT
# 聚合函数，窗口函数模拟的成本和收益不成正比。
SLOW_CALL_MS = 5000


def _ok_sum() -> Any:
    # ok 是 SmallInteger，MySQL 下不 cast 会把 SUM 结果算成 Decimal 字符串
    return func.sum(func.cast(AuditLog.ok, Integer))

def slow_cond() -> Any:
    """「慢调用」的判定，看板计数与审计明细筛选共用这一处。"""
    return AuditLog.latency_ms > SLOW_CALL_MS


def _slow_sum() -> Any:
    return func.sum(case((slow_cond(), 1), else_=0))

def _rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None

def _round1(value: Any) -> float | None:
    """保留一位小数，None 透传。

    ``_ms`` 是它的毫秒专用别名——飞轮要算「平均合入小时数」，用 ``_ms`` 读起来
    像单位错了；人均调用之类也内联过 ``round(x, 1)``。
    """
    return None if value is None else round(float(value), 1)


def _ms(value: Any) -> float | None:
    """耗时统一保留一位小数；AVG/SUM 在 MySQL 下回的是 Decimal。"""
    return round(float(value), 1) if value is not None else None

def _delta_pct(current: float | int, previous: float | int) -> float | None:
    """环比增减百分比；上期为 0 时无意义，返回 None 而不是伪造 100%。"""
    if not previous:
        return None
    return round((current - previous) / previous * 100, 1)

def _iso(value: Any) -> str:
    """MySQL 的 DATE() 在不同驱动下回 date 或 str，统一成 ISO 日期串。"""
    return value.isoformat() if hasattr(value, "isoformat") else str(value)
