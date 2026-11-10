"""时间窗归一化与分桶。

纯函数、不碰 DB —— 拆出来正是为了让它们能被单独测（tests/unit/test_analytics_window_metrics
开头就写明「锁定的是不依赖 DB 的那部分」）。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import func

from vangogh.common.errors import VangoghError
from vangogh.common.models import AuditLog
from vangogh.common.timebase import now_db

Granularity = Literal["day", "week"]

# 单次查询允许的最长时间窗；超出直接 400，避免运营手滑拉全量把库拖垮。
MAX_WINDOW_DAYS = 180
DEFAULT_WINDOW_DAYS = 30


def _to_naive_db(ts: datetime | None) -> datetime | None:
    """把带时区的入参折算成与 ``audit_log.ts`` 同基准的 naive 时间。

    这里的基准是 **DB 时钟**（见 :mod:`vangogh.common.timebase`）：``ts`` 靠
    ``server_default=func.now()`` 写入，取 MySQL 会话时区。此前本函数折算成 naive
    UTC，注释还写着「库里 ts 是 naive UTC」——那个前提是错的，于是省略上界的调用
    （``pulse`` 就是一个）拿 UTC 的「现在」去卡 CST 的 ``ts``，上界永远落后一个
    时区，整个工作日都看不到当天的数据。

    调用方传什么都有可能——前端 ``toISOString()`` 带 Z、手工 curl 带 +08:00、日期
    选择器又是裸的本地时间串。不在入口统一，后面任何与 :func:`now_db` 的比较都会抛
    "can't compare offset-naive and offset-aware"。裸串按本地时间解读（前端发的正是
    本地时间），因此原样通过。
    """
    if ts is None or ts.tzinfo is None:
        return ts
    return ts.astimezone().replace(tzinfo=None)

def parse_window(
    from_ts: datetime | None, to_ts: datetime | None
) -> tuple[datetime, datetime]:
    """归一化时间窗：默认近 30 天，右开区间，最长 180 天。"""
    from_ts, to_ts = _to_naive_db(from_ts), _to_naive_db(to_ts)
    end = to_ts or now_db()
    start = from_ts or (end - timedelta(days=DEFAULT_WINDOW_DAYS))
    if start >= end:
        raise VangoghError("BAD_TIME_RANGE", "起始时间必须早于结束时间", 400)
    if (end - start).days > MAX_WINDOW_DAYS:
        raise VangoghError(
            "TIME_RANGE_TOO_WIDE",
            f"时间窗最长 {MAX_WINDOW_DAYS} 天，请缩小范围",
            400,
            details={"max_days": MAX_WINDOW_DAYS},
        )
    return start, end

def _bucket_expr(granularity: Granularity) -> Any:
    """分桶表达式，返回桶的起始日期。

    周桶用 ``DATE(SUBDATE(ts, WEEKDAY(ts)))`` —— MySQL 的 WEEKDAY 周一为 0，
    因此减去它就落到本周一，与国内运营看周报的习惯一致。
    """
    if granularity == "week":
        return func.date(func.subdate(AuditLog.ts, func.weekday(AuditLog.ts)))
    return func.date(AuditLog.ts)

def _bucket_keys(start: datetime, end: datetime, granularity: Granularity) -> list[str]:
    """窗口内全部桶的键（ISO 日期串），用于补零。"""
    if granularity == "week":
        cur = (start - timedelta(days=start.weekday())).date()
        step = timedelta(days=7)
    else:
        cur = start.date()
        step = timedelta(days=1)
    end_date = end.date()
    keys: list[str] = []
    while cur <= end_date:
        keys.append(cur.isoformat())
        cur += step
    return keys

def _bucket_key_of(ts: datetime, granularity: Granularity) -> str:
    d = ts.date()
    if granularity == "week":
        d = d - timedelta(days=d.weekday())
    return d.isoformat()

def fill_buckets(
    rows_by_key: dict[str, dict[str, Any]],
    start: datetime,
    end: datetime,
    granularity: Granularity,
    zero: dict[str, Any],
) -> list[dict[str, Any]]:
    """按桶补零并排序。``rows_by_key`` 的键是 ISO 日期串。"""
    return [
        {"bucket": k, **(rows_by_key.get(k) or dict(zero))}
        for k in _bucket_keys(start, end, granularity)
    ]
