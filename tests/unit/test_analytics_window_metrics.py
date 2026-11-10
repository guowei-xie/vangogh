"""运营分析聚合的纯逻辑单测。

聚合 SQL 本身依赖 MySQL 方言（JSON_TABLE / WEEKDAY / TIMESTAMPDIFF），只能打真库
验证；这里锁定的是不依赖 DB 的那部分——时间窗守卫、分桶边界、空桶补零、来源
分流条件、比率与环比计算。这几处一旦漂移，看板数字会静默错，且很难被发现。
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from vangogh.admin.services.analytics import metrics as _metrics
from vangogh.admin.services.analytics import window as svc
from vangogh.common.errors import VangoghError
from vangogh.common.timebase import now_db

# --------------------------- 时间窗 ---------------------------


def test_parse_window_defaults_to_last_30_days():
    start, end = svc.parse_window(None, None)
    assert (end - start).days == svc.DEFAULT_WINDOW_DAYS


def test_parse_window_rejects_reversed_range():
    now = datetime(2026, 8, 6)
    with pytest.raises(VangoghError) as e:
        svc.parse_window(now, now - timedelta(days=1))
    assert e.value.code == "BAD_TIME_RANGE"


def test_parse_window_rejects_too_wide_range():
    end = datetime(2026, 8, 6)
    with pytest.raises(VangoghError) as e:
        svc.parse_window(end - timedelta(days=svc.MAX_WINDOW_DAYS + 1), end)
    assert e.value.code == "TIME_RANGE_TOO_WIDE"


def test_parse_window_normalizes_tz_aware_input():
    """前端 toISOString() 带 Z：不折算成 naive 会直接 500（不能比较 aware 与 naive）。

    折算的目标基准是 **DB 时钟**而不是 UTC——``audit_log.ts`` 靠
    ``server_default=func.now()`` 写入，取 MySQL 会话时区。这里断言的是不变式而不是
    绝对值：写死「+08:00 的 04:00 等于 UTC 的 20:00」会让这个测试在 UTC 的 CI 上和
    CST 的开发机上给出不同答案，而它想锁的其实是「按本地时区折算」这件事。
    """
    aware_end = datetime(2026, 8, 6, 4, 0, tzinfo=UTC)
    aware_start = datetime(2026, 8, 6, 4, 0, tzinfo=timezone(timedelta(hours=8)))
    start, end = svc.parse_window(aware_start - timedelta(days=1), aware_end)
    assert start.tzinfo is None and end.tzinfo is None
    assert end == aware_end.astimezone().replace(tzinfo=None)
    assert start == (aware_start - timedelta(days=1)).astimezone().replace(tzinfo=None)


def test_parse_window_default_end_uses_db_time_base():
    """省略上界时的默认「现在」必须与 ``audit_log.ts`` 同基准。

    这条是回归测试。此前默认上界取 naive UTC，而 ``ts`` 是 CST，于是上界永远落后
    一个时区：``pulse`` 卡在整个工作日里看不到当天的调用（生产实测当天 104 行、
    可见 0 行）。锁死「默认上界 == now_db()」，别再退回去。
    """
    before = now_db()
    _, end = svc.parse_window(None, None)
    after = now_db()
    assert before <= end <= after


def test_parse_window_mixed_aware_and_naive_does_not_raise():
    """一半带时区一半不带也不能炸——两个入参来自不同的前端控件。"""
    start, end = svc.parse_window(datetime(2026, 8, 1), datetime(2026, 8, 6, tzinfo=UTC))
    assert (end - start).days == 5


def test_parse_window_accepts_exactly_max_days():
    end = datetime(2026, 8, 6)
    start, _ = svc.parse_window(end - timedelta(days=svc.MAX_WINDOW_DAYS), end)
    assert (end - start).days == svc.MAX_WINDOW_DAYS


# --------------------------- 分桶 ---------------------------


def test_day_buckets_cover_both_endpoints():
    keys = svc._bucket_keys(datetime(2026, 8, 1, 13), datetime(2026, 8, 4, 2), "day")
    assert keys == ["2026-08-01", "2026-08-02", "2026-08-03", "2026-08-04"]


def test_week_buckets_start_on_monday():
    # 2026-08-06 是周四；窗口起点落在周中，首桶必须回退到本周一 08-03
    keys = svc._bucket_keys(datetime(2026, 7, 30), datetime(2026, 8, 6), "week")
    assert keys == ["2026-07-27", "2026-08-03"]
    for k in keys:
        assert datetime.fromisoformat(k).weekday() == 0


def test_bucket_key_of_matches_bucket_keys():
    """单点归桶与整窗补零必须用同一套边界，否则新增用户会落到错误的桶。"""
    ts = datetime(2026, 8, 5, 23, 59)
    assert svc._bucket_key_of(ts, "day") == "2026-08-05"
    assert svc._bucket_key_of(ts, "week") == "2026-08-03"
    assert svc._bucket_key_of(ts, "week") in svc._bucket_keys(
        datetime(2026, 8, 3), datetime(2026, 8, 6), "week"
    )


# --------------------------- 补零 ---------------------------


def test_fill_buckets_pads_missing_days_with_zero():
    zero = {"calls": 0}
    out = svc.fill_buckets(
        {"2026-08-02": {"calls": 7}},
        datetime(2026, 8, 1),
        datetime(2026, 8, 3),
        "day",
        zero,
    )
    assert [r["bucket"] for r in out] == ["2026-08-01", "2026-08-02", "2026-08-03"]
    assert [r["calls"] for r in out] == [0, 7, 0]


def test_fill_buckets_does_not_share_zero_dict_between_rows():
    """补零必须拷贝，否则改一行会污染所有空桶。"""
    zero = {"calls": 0}
    out = svc.fill_buckets({}, datetime(2026, 8, 1), datetime(2026, 8, 2), "day", zero)
    out[0]["calls"] = 99
    assert out[1]["calls"] == 0
    assert zero["calls"] == 0


# --------------------------- 来源分流 ---------------------------
# 判定口径本身的测试都在 tests/unit/test_audit_source.py —— 口径的家在
# common/audit_source，测试跟着口径走。这里只留分析层怎么用它。



# --------------------------- 比率与环比 ---------------------------


def test_rate_guards_zero_denominator():
    assert _metrics._rate(3, 4) == 0.75
    assert _metrics._rate(0, 0) is None


def test_delta_pct_returns_none_when_previous_is_zero():
    # 上期为 0 时任何增长都算不出百分比，返回 None 好过伪造 +100%
    assert _metrics._delta_pct(10, 0) is None
    assert _metrics._delta_pct(150, 100) == 50.0
    assert _metrics._delta_pct(50, 100) == -50.0


def test_iso_accepts_both_date_and_str():
    """MySQL 驱动对 DATE() 的返回类型不稳定，两种都要能归一化。"""
    assert _metrics._iso(datetime(2026, 8, 6).date()) == "2026-08-06"
    assert _metrics._iso("2026-08-06") == "2026-08-06"
