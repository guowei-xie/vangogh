"""单进程内存限流。多副本部署需另行设计跨进程计数。"""
from __future__ import annotations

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


_default = TokenBucket()


# 自检 / 路由探针类工具的 User-Agent 前缀，命中时旁路限流，避免它们探测多张表 / 多角色
# 时把自己限流。仅识别已知前缀，token 鉴权仍生效。
# - vangogh-doctor/   ：/vangogh:doctor 自检
# - vangogh-ask-probe/：/vangogh:ask 闸门的可达性 / 角色变化 / MCP 探活探针
_BYPASS_UA_PREFIXES: tuple[str, ...] = ("vangogh-doctor/", "vangogh-ask-probe/")


def is_bypass_user_agent(user_agent: str | None) -> bool:
    if not user_agent:
        return False
    return any(user_agent.startswith(p) for p in _BYPASS_UA_PREFIXES)


def check_rate(token_hash: str, user_agent: str | None = None) -> None:
    if is_bypass_user_agent(user_agent):
        return
    cfg = get_config().rate_limit
    _default.check(token_hash, cfg.per_second, cfg.per_minute)


# 对外取数服务（/api/v1）独立桶：与 MCP token 计数隔离。
# 限流键为 app_id（应用级共享限额，多 key 共享一个桶）——限流保护的是后端 DuckDB。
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
