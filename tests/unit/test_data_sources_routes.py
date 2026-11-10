"""数据源 introspect 路由：权限码注册、health/sync 审计落库（成败两路）。"""
from __future__ import annotations

import asyncio

import pytest

from vangogh.admin.auth import AdminPrincipal
from vangogh.admin.routes import introspect
from vangogh.common.errors import DataSourceUnavailable, VangoghError
from vangogh.common.models import AuditLog
from vangogh.common.permissions import PERMISSION_BY_CODE, PERMISSION_CODES
from tests.unit.fake_db import FakeSession


def _principal() -> AdminPrincipal:
    return AdminPrincipal(
        username="ops",
        display_name="ops",
        is_super=False,
        permission_codes=PERMISSION_CODES,
        source="token",
        user_id=1,
    )


def _audits(session: FakeSession) -> list[AuditLog]:
    return [r for r in session.added if isinstance(r, AuditLog)]


def test_permission_codes_registered():
    """路由依赖的两个权限码必须在注册表里（require_perm 未知码会 500）。"""
    assert "data_sources.read" in PERMISSION_CODES
    assert "data_sources.write" in PERMISSION_CODES
    # code == module.action 不变量
    assert PERMISSION_BY_CODE["data_sources.read"].module == "data_sources"
    assert PERMISSION_BY_CODE["data_sources.write"].action == "write"


def test_health_success_writes_audit(monkeypatch):
    async def fake_health(code):
        return {"code": code, "me": {"app_code": "vangogh"}}

    monkeypatch.setattr(introspect.remote_source_svc, "source_health", fake_health)
    session = FakeSession()
    out = asyncio.run(
        introspect.remote_source_health("example", session=session, principal=_principal())  # type: ignore[arg-type]
    )
    assert out["me"]["app_code"] == "vangogh"
    (audit,) = _audits(session)
    assert audit.tool == "admin.data_source.health"
    assert audit.ok == 1
    assert audit.details == {"actor": "ops", "source_code": "example"}


def test_health_failure_writes_audit(monkeypatch):
    async def fake_health(code):
        raise DataSourceUnavailable(code, "远端返回 404")

    monkeypatch.setattr(introspect.remote_source_svc, "source_health", fake_health)
    session = FakeSession()
    with pytest.raises(VangoghError):
        asyncio.run(
            introspect.remote_source_health(
                "example", session=session, principal=_principal()  # type: ignore[arg-type]
            )
        )
    (audit,) = _audits(session)
    assert audit.ok == 0
    assert audit.err_code == "DATA_SOURCE_UNAVAILABLE"


def test_sync_success_writes_audit(monkeypatch):
    async def fake_sync(session, code, tables):
        return {
            "code": code,
            "upserted": [{"name": "fact_order_cost", "columns_added": [], "columns_removed": []}],
            "conflicts": [{"name": "t_taken", "conflict_with": "local"}],
            "not_found": ["nope"],
            "not_ready": [],
        }

    monkeypatch.setattr(introspect.remote_source_svc, "sync_tables", fake_sync)
    session = FakeSession()
    out = asyncio.run(
        introspect.sync_remote_source_tables(
            "example",
            introspect.SyncSourceTablesReq(tables=["fact_order_cost", "t_taken", "nope"]),
            session=session,  # type: ignore[arg-type]
            principal=_principal(),
        )
    )
    assert out["conflicts"][0]["name"] == "t_taken"
    (audit,) = _audits(session)
    assert audit.tool == "admin.data_source.sync_tables"
    assert audit.ok == 1
    assert audit.rows_returned == 1
    assert audit.details["conflicts"] == ["t_taken"]
    assert audit.details["not_found"] == ["nope"]


def test_sync_failure_writes_audit(monkeypatch):
    async def fake_sync(session, code, tables):
        raise DataSourceUnavailable(code, "网络请求失败")

    monkeypatch.setattr(introspect.remote_source_svc, "sync_tables", fake_sync)
    session = FakeSession()
    with pytest.raises(VangoghError):
        asyncio.run(
            introspect.sync_remote_source_tables(
                "example",
                introspect.SyncSourceTablesReq(),
                session=session,  # type: ignore[arg-type]
                principal=_principal(),
            )
        )
    (audit,) = _audits(session)
    assert audit.ok == 0
    assert audit.err_code == "DATA_SOURCE_UNAVAILABLE"


def test_list_sources_route(monkeypatch):
    async def fake_list(session):
        return [{"code": "example", "api_key_configured": True}]

    monkeypatch.setattr(introspect.remote_source_svc, "list_sources", fake_list)
    session = FakeSession()
    out = asyncio.run(
        introspect.list_remote_sources(session=session, _p=_principal())  # type: ignore[arg-type]
    )
    assert out["sources"][0]["code"] == "example"
