"""客户端脚本调用网关的统一 HTTP 封装（纯标准库）。

失败被归成几类，调用方据此给用户**对症**的提示，而不是一律说「网关不可达」：

- ``auth``          401：token 无效、过期或被停用 → 联系管理员换 token 后 /vangogh:token-set
- ``rate_limited``  429：调用太频繁 → 稍等几秒重试
- ``network``       连不上 / 超时 → 检查网络、VPN 与网关地址
- ``http``          其它 HTTP 错误（带状态码与错误码）
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

from vangogh_version import user_agent as _user_agent  # type: ignore  # 同目录

# 带真实插件版本，网关审计里能看出用户跑的是哪一版客户端
USER_AGENT = _user_agent("claude-client")

KIND_HINTS = {
    "auth": "token 无效、已过期或被停用：请联系管理员重置，再运行 /vangogh:token-set <token>",
    "rate_limited": "调用过于频繁被限流：请等几秒再试",
    "network": "连不上网关：请检查网络 / VPN，以及 ~/.vangogh/env 里的网关地址",
    "http": "网关返回错误",
    "config": "缺少 token 或网关地址：请运行 /vangogh:token-set <token>，再运行 /vangogh:doctor",
}


class GatewayResult:
    __slots__ = ("status", "body", "kind", "detail", "retry_after")

    def __init__(self, status: int, body: Any, kind: str, detail: str = "") -> None:
        self.status = status
        self.body = body
        self.kind = kind  # ok / auth / rate_limited / network / http / config
        self.detail = detail
        self.retry_after = 0.0

    @property
    def ok(self) -> bool:
        return self.kind == "ok"

    @property
    def timed_out(self) -> bool:
        return self.kind == "network" and self.detail == "timeout"

    def hint(self) -> str:
        if self.timed_out:
            return "网关响应超时：网关或数据源可能正忙，请稍后重试"
        base = KIND_HINTS.get(self.kind, "")
        if self.kind == "http":
            code = ""
            if isinstance(self.body, dict) and isinstance(self.body.get("error"), dict):
                code = str(self.body["error"].get("code") or "")
            return f"{base}（HTTP {self.status}{' ' + code if code else ''}）"
        return base


def classify(status: int) -> str:
    if 200 <= status < 300:
        return "ok"
    # 只有 401 是 token 问题；403 是角色或表权限不够，提示重设 token 会把人带偏
    if status == 401:
        return "auth"
    if status == 429:
        return "rate_limited"
    return "http"


def post_json(url: str, token: str, body: Any, timeout: float = 10.0, user_agent: str = USER_AGENT,
              retry_429: int = 2) -> GatewayResult:
    """被限流（429）时按 Retry-After 等一下再试（最多等 2 秒、重试 retry_429 次）。

    网关按 token 限流，自检 / 并发探测一次会发好几个请求；与其让用户看到「被限流」，
    不如在这里排一下队。
    """
    res = _post_once(url, token, body, timeout, user_agent)
    while res.kind == "rate_limited" and retry_429 > 0:
        retry_429 -= 1
        time.sleep(min(2.0, max(0.2, res.retry_after)))
        res = _post_once(url, token, body, timeout, user_agent)
    return res


def _post_once(url: str, token: str, body: Any, timeout: float, user_agent: str) -> GatewayResult:
    if not url or not token:
        return GatewayResult(0, None, "config")
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": user_agent,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8") or "null"
            try:
                return GatewayResult(resp.status, json.loads(raw), "ok")
            except json.JSONDecodeError:
                return GatewayResult(resp.status, None, "http", "响应不是 JSON")
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8") or "null")
        except Exception:  # noqa: BLE001
            payload = None
        res = GatewayResult(exc.code, payload, classify(exc.code))
        try:
            res.retry_after = float(exc.headers.get("Retry-After") or 1)
        except (TypeError, ValueError):
            res.retry_after = 1.0
        return res
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        # 超时单独标出来：网关在、只是慢，和「连不上」不是一回事，调用方可据此给不同提示。
        timed_out = isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError)
        return GatewayResult(0, None, "network", "timeout" if timed_out else type(exc).__name__)


def call_tool(gateway: str, token: str, tool: str, body: Any, timeout: float = 10.0) -> GatewayResult:
    """REST 通道：POST {gateway}/mcp/v1/{tool}。"""
    return post_json(f"{gateway.rstrip('/')}/mcp/v1/{tool}", token, body, timeout)


def rpc(gateway: str, token: str, method: str, params: dict | None = None, rid: int = 1,
        timeout: float = 10.0) -> GatewayResult:
    """MCP JSON-RPC 通道：POST {gateway}/mcp/v1。"""
    body = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}
    return post_json(f"{gateway.rstrip('/')}/mcp/v1", token, body, timeout)
