"""本次请求的来源信息（通道、客户端标识、协议版本），供审计统一取用。

两条通道的入口各自写一次，``audit.write_audit`` 读出来合并进 details。这样自己写审计的
run_query / run_template_sql / submit_feedback 不用改签名也能带上来源，运营能按
「哪个客户端的哪个版本、走哪条通道」看调用量和失败率。

用 contextvar 而不是层层传参：一个请求就是一个 asyncio 任务（及其子任务），天然隔离。
"""
from __future__ import annotations

from contextvars import ContextVar
from typing import Any

from fastapi import Request

#: 客户端自报的统一标识头，格式 ``vangogh-<渠道>/<插件版本>``；两套插件的连接 helper
#: 和脚本都会带。没带时退回 User-Agent。
CLIENT_HEADER = "X-Vangogh-Client"
_MAX_LEN = 120

_meta: ContextVar[dict[str, Any] | None] = ContextVar("vangogh_request_meta", default=None)


def client_label(request: Request) -> str | None:
    raw = request.headers.get(CLIENT_HEADER) or request.headers.get("user-agent") or ""
    raw = raw.strip()
    return raw[:_MAX_LEN] or None


def set_request_meta(**fields: Any) -> None:
    """覆盖或补充本请求的来源信息；值为 None 的字段不写。"""
    cur = dict(_meta.get() or {})
    cur.update({k: v for k, v in fields.items() if v is not None})
    _meta.set(cur)


def current_request_meta() -> dict[str, Any]:
    return dict(_meta.get() or {})
