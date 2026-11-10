"""共享的 httpx AsyncClient 替身注入。

把被测模块内 ``httpx.AsyncClient(...)`` 换成指定 transport 的版本。
``kwargs.pop("transport")`` 是防御：若被测代码未来自己传 transport，
不 pop 会与注入的 transport 形成重复关键字参数。

test_lark_client.py 早于本模块、内联了同样的工厂（MockTransport 特化版）；
新测试请用本模块，勿再复制。
"""
from __future__ import annotations

import httpx
import pytest


def install_httpx_transport(
    monkeypatch: pytest.MonkeyPatch, module, transport: httpx.AsyncBaseTransport
) -> None:
    original = httpx.AsyncClient

    def _factory(**kwargs):
        kwargs.pop("transport", None)
        return original(transport=transport, **kwargs)

    monkeypatch.setattr(module.httpx, "AsyncClient", _factory)
