"""数据应用限流单测。

守护点：生效限额解析单点（resolve_app_limits：覆盖值优先、缺省回退
[external_api] 默认）、同应用多 key 共享一个桶、与 MCP token 桶完全隔离、
check_rate 仍沿用 [rate_limit] 全局配置。
"""
from __future__ import annotations

import pytest

from vangogh.common.errors import RateLimited
from vangogh.gateway import rate_limit
from vangogh.gateway.rate_limit import (
    TokenBucket,
    check_app_rate,
    resolve_app_limits,
)


def test_bucket_enforces_given_limits():
    bucket = TokenBucket()
    bucket.check("k1", 2, 100)
    bucket.check("k1", 2, 100)
    with pytest.raises(RateLimited) as exc:
        bucket.check("k1", 2, 100)
    assert exc.value.details["limit"] == 2
    assert exc.value.details["window_sec"] == 1


def test_check_rate_uses_rate_limit_config(monkeypatch: pytest.MonkeyPatch):
    # MCP 通道用 [rate_limit] 全局配置（默认突发 10 次）
    monkeypatch.setattr(rate_limit, "_mcp", rate_limit.BurstLimiter())
    for _ in range(10):
        rate_limit.check_rate("k2", hits_backend=True)
    with pytest.raises(RateLimited):
        rate_limit.check_rate("k2", hits_backend=True)


def test_app_rate_shared_across_keys(monkeypatch: pytest.MonkeyPatch):
    # 同一 app_id 的两把 key 共享一个桶：限流键是应用不是 key
    monkeypatch.setattr(rate_limit, "_external", TokenBucket())
    check_app_rate(1, per_second=2, per_minute=100)
    check_app_rate(1, per_second=2, per_minute=100)
    with pytest.raises(RateLimited):
        check_app_rate(1, per_second=2, per_minute=100)
    # 另一个应用不受影响
    check_app_rate(2, per_second=2, per_minute=100)


def test_app_bucket_isolated_from_mcp_bucket(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(rate_limit, "_external", TokenBucket())
    monkeypatch.setattr(rate_limit, "_mcp", rate_limit.BurstLimiter())
    # 打满应用桶后，MCP token 桶不受影响
    check_app_rate(9, per_second=1, per_minute=100)
    with pytest.raises(RateLimited):
        check_app_rate(9, per_second=1, per_minute=100)
    rate_limit.check_rate("app:9", hits_backend=True)  # MCP 桶独立计数，同名键也不冲突


def test_resolve_app_limits_prefers_override_then_config(
    monkeypatch: pytest.MonkeyPatch,
):
    from vangogh.common.config import ExternalApiCfg, get_config

    cfg = get_config()
    monkeypatch.setattr(
        cfg, "external_api", ExternalApiCfg(default_per_second=1, default_per_minute=99)
    )
    assert resolve_app_limits(None, None) == (1, 99)
    assert resolve_app_limits(7, None) == (7, 99)
    assert resolve_app_limits(None, 3) == (1, 3)


def test_app_rate_uses_external_api_defaults(monkeypatch: pytest.MonkeyPatch):
    from vangogh.common.config import ExternalApiCfg, get_config

    monkeypatch.setattr(rate_limit, "_external", TokenBucket())
    cfg = get_config()
    monkeypatch.setattr(
        cfg, "external_api", ExternalApiCfg(default_per_second=1, default_per_minute=100)
    )
    check_app_rate(3, None, None)
    with pytest.raises(RateLimited) as exc:
        check_app_rate(3, None, None)
    assert exc.value.details["limit"] == 1
