"""lark_client：token 缓存、飞书错误码映射、发送/更新卡片。"""
from __future__ import annotations

import json

import httpx
import pytest

from vangogh.common import lark_client
from vangogh.common.errors import VangoghError


def _install_transport(monkeypatch, handler):
    """把 lark_client 内部创建的 AsyncClient 换成 MockTransport 版本。"""
    original = httpx.AsyncClient

    def _factory(**kwargs):
        kwargs.pop("transport", None)
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(lark_client.httpx, "AsyncClient", _factory)


@pytest.fixture(autouse=True)
def _reset_token_cache():
    lark_client._reset_token_cache_for_tests()
    yield
    lark_client._reset_token_cache_for_tests()


async def test_send_card_returns_message_id_and_caches_token(monkeypatch):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("tenant_access_token/internal"):
            return httpx.Response(
                200, json={"code": 0, "tenant_access_token": "t-x", "expire": 7200}
            )
        assert request.headers["Authorization"] == "Bearer t-x"
        body = json.loads(request.content)
        assert body["msg_type"] == "interactive"
        assert request.url.params["receive_id_type"] == "open_id"
        return httpx.Response(200, json={"code": 0, "data": {"message_id": "om_1"}})

    _install_transport(monkeypatch, handler)

    mid1 = await lark_client.send_card("ou_a", {"schema": "2.0"})
    mid2 = await lark_client.send_card("ou_b", {"schema": "2.0"})
    assert mid1 == mid2 == "om_1"
    # token 只取一次，两次发送复用缓存
    assert calls.count("/open-apis/auth/v3/tenant_access_token/internal") == 1
    assert calls.count("/open-apis/im/v1/messages") == 2


async def test_lark_error_code_raises_vangogh_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("tenant_access_token/internal"):
            return httpx.Response(
                200, json={"code": 0, "tenant_access_token": "t-x", "expire": 7200}
            )
        return httpx.Response(200, json={"code": 230013, "msg": "user not in scope"})

    _install_transport(monkeypatch, handler)

    with pytest.raises(VangoghError) as ei:
        await lark_client.send_card("ou_a", {})
    assert ei.value.code == "LARK_API_ERROR"
    assert ei.value.details["lark_code"] == 230013


async def test_patch_card_hits_message_path(monkeypatch):
    paths: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append((request.method, request.url.path))
        if request.url.path.endswith("tenant_access_token/internal"):
            return httpx.Response(
                200, json={"code": 0, "tenant_access_token": "t-x", "expire": 7200}
            )
        return httpx.Response(200, json={"code": 0})

    _install_transport(monkeypatch, handler)

    await lark_client.patch_card("om_9", {"schema": "2.0"})
    assert ("PATCH", "/open-apis/im/v1/messages/om_9") in paths


async def test_token_endpoint_error_raises(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 10003, "msg": "invalid app_secret"})

    _install_transport(monkeypatch, handler)

    with pytest.raises(VangoghError) as ei:
        await lark_client.get_tenant_access_token()
    assert ei.value.details["lark_code"] == 10003
