"""rate_limit 旁路名单单测。

守护回归：doctor 自检与 ask 闸门探针两类 UA 都必须命中限流旁路，否则它们探多张表 /
多角色 / MCP 握手时会把自己限到 RATE_LIMITED（曾因 ask 探针 UA 不在名单内而真实发生）。
"""
from __future__ import annotations

from vangogh.gateway import rate_limit
from vangogh.gateway.rate_limit import is_bypass_user_agent


def test_known_probe_prefixes_bypass() -> None:
    assert is_bypass_user_agent("vangogh-doctor/0.1.0") is True
    assert is_bypass_user_agent("vangogh-ask-probe/0.1") is True


def test_non_probe_ua_not_bypassed() -> None:
    assert is_bypass_user_agent("Mozilla/5.0") is False
    assert is_bypass_user_agent("python-urllib/3.12") is False
    assert is_bypass_user_agent("") is False
    assert is_bypass_user_agent(None) is False


def test_bypass_ua_skips_limiter_regardless_of_volume() -> None:
    # 旁路 UA 命中时 check_rate 直接返回、不进滑动窗口；连打远超秒级上限也绝不抛 RateLimited。
    for _ in range(100):
        rate_limit.check_rate("tok-hash-xyz", user_agent="vangogh-ask-probe/0.1")
