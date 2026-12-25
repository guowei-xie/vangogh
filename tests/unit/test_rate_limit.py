"""MCP 通道限流。

守护点：
- 只数工具调用：握手、取工具清单、心跳、通知不计。
- 取数类工具允许短时突发（令牌桶），桶空即拒；其余工具只受宽松的分钟上限。
- 不再按 User-Agent 豁免：请求头谁都能改，豁免等于没有限流。
"""
from __future__ import annotations

import pytest

from vangogh.common.errors import RateLimited
from vangogh.gateway import rate_limit
from vangogh.gateway.mcp_handlers import TOOL_REGISTRY
from vangogh.gateway.rate_limit import BurstLimiter, check_rate


@pytest.fixture(autouse=True)
def _fresh_limiter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rate_limit, "_mcp", BurstLimiter())


def test_data_tools_are_marked_in_registry() -> None:
    """取数类工具在注册表上标 hits_backend；新增取数工具忘了标，会落到宽松档位。"""
    marked = {n for n, td in TOOL_REGISTRY.items() if td.hits_backend}
    assert marked == {"run_query", "run_template_sql", "describe_table", "list_tables"}


def test_burst_of_ten_then_rejected() -> None:
    for _ in range(10):
        check_rate("tok", hits_backend=TOOL_REGISTRY["run_query"].hits_backend)
    with pytest.raises(RateLimited) as exc:
        check_rate("tok", hits_backend=TOOL_REGISTRY["run_query"].hits_backend)
    assert exc.value.details["window_sec"] == 1
    assert exc.value.code == "RATE_LIMITED"


def test_bucket_refills_over_time(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr(rate_limit.time, "monotonic", lambda: clock[0])
    for _ in range(10):
        check_rate("tok", hits_backend=TOOL_REGISTRY["run_query"].hits_backend)
    with pytest.raises(RateLimited):
        check_rate("tok", hits_backend=TOOL_REGISTRY["run_query"].hits_backend)
    clock[0] += 1.0  # 每秒补 5 个
    for _ in range(5):
        check_rate("tok", hits_backend=TOOL_REGISTRY["run_query"].hits_backend)
    with pytest.raises(RateLimited):
        check_rate("tok", hits_backend=TOOL_REGISTRY["run_query"].hits_backend)


def test_minute_cap_on_data_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [0.0]
    monkeypatch.setattr(rate_limit.time, "monotonic", lambda: clock[0])
    for _ in range(60):
        check_rate("tok", hits_backend=TOOL_REGISTRY["describe_table"].hits_backend)
        clock[0] += 0.5  # 每秒 2 次，令牌桶不会空
    with pytest.raises(RateLimited) as exc:
        check_rate("tok", hits_backend=TOOL_REGISTRY["describe_table"].hits_backend)
    assert exc.value.details["window_sec"] == 60


def test_meta_tools_not_limited_per_second() -> None:
    """/ask 的并发可达性探测、doctor 自检都属于非取数类工具：一下发几十次也不被限住。"""
    for _ in range(50):
        check_rate("tok", hits_backend=TOOL_REGISTRY["check_role_reachability"].hits_backend)
        check_rate("tok", hits_backend=TOOL_REGISTRY["list_role_packs"].hits_backend)


def test_meta_and_data_buckets_are_separate() -> None:
    for _ in range(100):
        check_rate("tok", hits_backend=TOOL_REGISTRY["get_system_agent"].hits_backend)
    for _ in range(10):
        check_rate("tok", hits_backend=TOOL_REGISTRY["run_query"].hits_backend)


def test_no_user_agent_bypass_left() -> None:
    assert not hasattr(rate_limit, "is_bypass_user_agent")
    assert "doctor" not in rate_limit.check_rate.__code__.co_names
