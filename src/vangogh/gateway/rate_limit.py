"""单进程内存限流。多副本部署需另行设计跨进程计数。"""
from __future__ import annotations

import math
import time
from collections import deque
from threading import Lock

from vangogh.common.config import get_config
from vangogh.common.errors import RateLimited


class TokenBucket:
    """基于滑动窗口的双粒度限流器（秒级 + 分钟级）。

    单进程内存实现；若改为多副本横向扩展，需替换为跨进程的原子计数器。
    """

    def __init__(self) -> None:
        self._sec: dict[str, deque[float]] = {}
        self._min: dict[str, deque[float]] = {}
        self._lock = Lock()  # 异步环境中仍需线程锁保护共享字典

    def check(self, key: str, per_second: int, per_minute: int) -> None:
        """检查并记录一次请求，超出限额立即抛 RateLimited。

        纯机制层：限额必须由调用方显式传入，默认值解析属于各通道的策略
        （见 check_rate / check_app_rate），不在此回退，避免新通道静默
        继承错误的配置段。
        deque 头部存最早时间戳，尾部追加当前时间；
        先弹出过期条目再计数，保证窗口内精确计数。
        触发限流时附带 retry_after / window_sec / limit，供中间件设置响应头。
        """
        limit_s, limit_m = per_second, per_minute
        now = time.monotonic()
        with self._lock:
            s = self._sec.setdefault(key, deque())
            m = self._min.setdefault(key, deque())
            # 清除已滑出 1s / 60s 窗口的旧记录
            while s and now - s[0] > 1:
                s.popleft()
            while m and now - m[0] > 60:
                m.popleft()
            if len(s) >= limit_s:
                retry = max(1, int(1 - (now - s[0])) + 1)
                raise RateLimited(retry_after=retry, window_sec=1, limit=limit_s)
            if len(m) >= limit_m:
                retry = max(1, int(60 - (now - m[0])) + 1)
                raise RateLimited(retry_after=retry, window_sec=60, limit=limit_m)
            s.append(now)
            m.append(now)


class BurstLimiter:
    """MCP 通道限流：令牌桶（允许短时突发）+ 分钟级滑动窗口。

    令牌桶：容量 burst，每秒补 rate 个；桶空即拒。分钟窗口：60 秒内最多 per_minute 次。
    rate 为 None 时只看分钟窗口（非取数类工具）。单进程内存实现，多副本需换跨进程计数。
    """

    def __init__(self) -> None:
        self._tokens: dict[str, tuple[float, float]] = {}  # key -> (剩余令牌, 上次补充时刻)
        self._min: dict[str, deque[float]] = {}
        self._lock = Lock()

    def check(self, key: str, *, rate: int | None, burst: int, per_minute: int) -> None:
        now = time.monotonic()
        with self._lock:
            m = self._min.setdefault(key, deque())
            while m and now - m[0] > 60:
                m.popleft()
            if len(m) >= per_minute:
                retry = max(1, int(60 - (now - m[0])) + 1)
                raise RateLimited(retry_after=retry, window_sec=60, limit=per_minute)
            if rate is not None:
                tokens, last = self._tokens.get(key, (float(burst), now))
                tokens = min(float(burst), tokens + (now - last) * rate)
                if tokens < 1:
                    retry = max(1, math.ceil((1 - tokens) / rate))
                    self._tokens[key] = (tokens, now)
                    raise RateLimited(retry_after=retry, window_sec=1, limit=rate)
                self._tokens[key] = (tokens - 1, now)
            m.append(now)


_mcp = BurstLimiter()

def check_rate(token_hash: str, *, hits_backend: bool) -> None:
    """MCP 工具调用限流（REST 与 JSON-RPC 两条通道共用，入口在 tool_audit.execute_tool）。

    ``hits_backend`` 取自 ``ToolDef``：取数类工具按令牌桶严格限流，其余只受宽松的分钟上限。
    不再按 User-Agent 豁免：请求头谁都能改，豁免等于没有限流。原先需要豁免的
    自检与探测都是非取数类工具，现在落在宽松的分钟上限里，自然不会被误伤。
    """
    cfg = get_config().rate_limit
    if hits_backend:
        _mcp.check(f"{token_hash}:data", rate=cfg.per_second, burst=cfg.burst,
                   per_minute=cfg.per_minute)
    else:
        _mcp.check(f"{token_hash}:meta", rate=None, burst=0, per_minute=cfg.meta_per_minute)


# 对外取数服务（/api/v1）独立桶：与 MCP token 计数隔离。
# 限流键为 app_id（应用级共享限额，多 key 共享一个桶）——限流保护的是后端业务库。
_external = TokenBucket()


def resolve_app_limits(
    per_second: int | None, per_minute: int | None
) -> tuple[int, int]:
    """数据应用生效限额的唯一解析点：应用覆盖值优先，缺省回退 [external_api] 默认。

    执法（check_app_rate）与自检展示（/api/v1/me）都消费本函数，保证对接方
    看到的数字就是实际执法值。
    """
    cfg = get_config().external_api
    return (
        per_second if per_second is not None else cfg.default_per_second,
        per_minute if per_minute is not None else cfg.default_per_minute,
    )


def check_app_rate(
    app_id: int,
    per_second: int | None = None,
    per_minute: int | None = None,
) -> None:
    """数据应用限流；应用未单独配置时用 [external_api] 段默认值。"""
    limit_s, limit_m = resolve_app_limits(per_second, per_minute)
    _external.check(f"app:{app_id}", limit_s, limit_m)
