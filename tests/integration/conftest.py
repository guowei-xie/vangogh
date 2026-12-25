"""integration 公用 fixture。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from vangogh.common.auth import TokenCtx
from vangogh.gateway import server as server_mod
from vangogh.gateway.server import app as gateway_app


@pytest.fixture
def authed_client():
    """跳过真正的 DB 鉴权，注入一个伪 TokenCtx。"""

    async def _fake_auth():
        return (
            TokenCtx(token_id=1, token_hash="t", user_label="tester", role_pack_ids=frozenset()),
            None,
        )

    gateway_app.dependency_overrides[server_mod._auth_dep] = _fake_auth
    with TestClient(gateway_app) as c:
        yield c
    gateway_app.dependency_overrides.pop(server_mod._auth_dep, None)
