"""check_role_reachability handler 行为：

- 全可达：tables_ok 列出所有 ACL 表，tables_unreachable 为空
- 部分不可达：把 backend 错误码 + hint 收集到 tables_unreachable
- 一张表的失败不阻止其它表继续探针（容错）

handler 依赖 resolve_role / load_role_acl / execute_select，单测全部 monkeypatch
掉，避免引入真实数据库；reachability 的行为本身才是被测对象。
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

import pytest

from vangogh.common.errors import (
    BackendTableMissing,
    BusinessDbUnavailable,
)
from vangogh.gateway import mcp_handlers
from vangogh.gateway.mcp_handlers import RoleScopedReq, check_role_reachability


@dataclass
class _FakeRole:
    id: int = 1
    code: str = "ecom_ops_analyst"


@dataclass
class _FakeACL:
    allowed_tables: dict
    row_filters: dict | None = None


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture
def patched(monkeypatch: pytest.MonkeyPatch):
    async def fake_resolve_role(session, ctx, code):
        return _FakeRole(code=code)

    async def fake_load_tables_meta(session, names):
        return {}  # 默认全部表未登记元数据 → 按本地探针处理

    monkeypatch.setattr(mcp_handlers, "resolve_role", fake_resolve_role)
    monkeypatch.setattr(mcp_handlers, "load_tables_meta", fake_load_tables_meta)
    return monkeypatch


def test_all_tables_reachable(patched):
    acl = _FakeACL(allowed_tables={"good_a": ["*"], "good_b": ["*"]})

    async def fake_load_acl(session, role):
        return acl

    async def fake_execute(sql):
        return [], []

    patched.setattr(mcp_handlers, "load_role_acl", fake_load_acl)
    patched.setattr(mcp_handlers, "execute_select", fake_execute)

    result = _run(check_role_reachability(None, None, RoleScopedReq(role_code="r")))
    assert result["role_code"] == "r"
    assert result["tables_ok"] == ["good_a", "good_b"]
    assert result["tables_unreachable"] == []
    assert result["checked_at"].endswith("Z")


def test_mixed_reachability_carries_hint(patched):
    acl = _FakeACL(allowed_tables={"ok_one": ["*"], "missing_two": ["*"]})

    async def fake_load_acl(session, role):
        return acl

    async def fake_execute(sql):
        if "missing_two" in sql:
            raise BackendTableMissing("missing_two")
        return [], []

    patched.setattr(mcp_handlers, "load_role_acl", fake_load_acl)
    patched.setattr(mcp_handlers, "execute_select", fake_execute)

    result = _run(check_role_reachability(None, None, RoleScopedReq(role_code="r")))
    assert result["tables_ok"] == ["ok_one"]
    assert len(result["tables_unreachable"]) == 1
    entry = result["tables_unreachable"][0]
    assert entry["table"] == "missing_two"
    assert entry["code"] == "BACKEND_TABLE_MISSING"
    # hint 来自 BackendTableMissing.details，应当一并透传
    assert entry.get("hint")
    # 服务端不再下发具体客户端命令（两套客户端命令名不同）
    assert "fix_command" not in entry


def test_one_failure_does_not_short_circuit(patched):
    """容错：任意一张表的失败不应阻止其它表继续探针。"""
    acl = _FakeACL(
        allowed_tables={"a_db_down": ["*"], "b_ok": ["*"], "c_missing": ["*"]}
    )

    async def fake_load_acl(session, role):
        return acl

    async def fake_execute(sql):
        if "a_db_down" in sql:
            raise BusinessDbUnavailable("connection refused")
        if "c_missing" in sql:
            raise BackendTableMissing("c_missing")
        return [], []

    patched.setattr(mcp_handlers, "load_role_acl", fake_load_acl)
    patched.setattr(mcp_handlers, "execute_select", fake_execute)

    result = _run(check_role_reachability(None, None, RoleScopedReq(role_code="r")))
    assert result["tables_ok"] == ["b_ok"]
    codes = sorted(e["code"] for e in result["tables_unreachable"])
    assert codes == ["BACKEND_TABLE_MISSING", "BUSINESS_DB_UNAVAILABLE"]


def test_remote_table_probes_config_not_local(patched):
    """远程源的表不打本地 DuckDB（会误报 BACKEND_TABLE_MISSING），也不发远端
    请求（探活跑在会话启动，不烧远端限流）——只校验 config 段可用。"""
    from vangogh.common.config import AppConfig, DataSourceCfg
    from vangogh.common.models import TablesMeta

    acl = _FakeACL(allowed_tables={"fact_remote": ["*"], "t_local": ["*"]})

    async def fake_load_acl(session, role):
        return acl

    async def fake_load_tables_meta(session, names):
        return {
            "fact_remote": TablesMeta(
                name="fact_remote", columns_json=[], source_code="example"
            )
        }

    async def fake_execute(sql):
        assert "fact_remote" not in sql  # 远程表绝不落本地探针
        return [], []

    patched.setattr(mcp_handlers, "load_role_acl", fake_load_acl)
    patched.setattr(mcp_handlers, "load_tables_meta", fake_load_tables_meta)
    patched.setattr(mcp_handlers, "execute_select", fake_execute)

    cfg_ok = AppConfig(
        data_sources={"example": DataSourceCfg(enabled=True, base_url="https://x", api_key="k")}
    )
    patched.setattr(mcp_handlers, "get_config", lambda: cfg_ok)
    result = _run(check_role_reachability(None, None, RoleScopedReq(role_code="r")))
    assert result["tables_ok"] == ["fact_remote", "t_local"]

    # 源被禁用/未配置 → 归 unreachable，code=DATA_SOURCE_UNAVAILABLE
    patched.setattr(mcp_handlers, "get_config", lambda: AppConfig())
    result = _run(check_role_reachability(None, None, RoleScopedReq(role_code="r")))
    assert result["tables_ok"] == ["t_local"]
    (entry,) = result["tables_unreachable"]
    assert entry["table"] == "fact_remote"
    assert entry["code"] == "DATA_SOURCE_UNAVAILABLE"


def test_probes_run_concurrently_with_cap(patched):
    """本地表并发探测，同时在跑的不超过 PROBE_CONCURRENCY。"""
    tables = {f"t{i}": ["*"] for i in range(10)}
    acl = _FakeACL(allowed_tables=tables)
    state = {"now": 0, "peak": 0}

    async def fake_load_acl(session, role):
        return acl

    async def fake_execute(sql):
        state["now"] += 1
        state["peak"] = max(state["peak"], state["now"])
        await asyncio.sleep(0.01)
        state["now"] -= 1
        return [], []

    patched.setattr(mcp_handlers, "load_role_acl", fake_load_acl)
    patched.setattr(mcp_handlers, "execute_select", fake_execute)
    result = _run(check_role_reachability(None, None, RoleScopedReq(role_code="r")))
    assert len(result["tables_ok"]) == 10
    assert 1 < state["peak"] <= mcp_handlers.PROBE_CONCURRENCY


def test_probe_total_timeout_marks_slow_tables(patched):
    """总时限到了还没回来的表标 PROBE_TIMEOUT，其余照常返回。"""
    acl = _FakeACL(allowed_tables={"fast": ["*"], "stuck": ["*"]})

    async def fake_load_acl(session, role):
        return acl

    async def fake_execute(sql):
        if "stuck" in sql:
            await asyncio.sleep(10)
        return [], []

    patched.setattr(mcp_handlers, "load_role_acl", fake_load_acl)
    patched.setattr(mcp_handlers, "execute_select", fake_execute)
    patched.setattr(mcp_handlers, "PROBE_TOTAL_TIMEOUT_S", 0.05)
    result = _run(check_role_reachability(None, None, RoleScopedReq(role_code="r")))
    assert result["tables_ok"] == ["fast"]
    assert [(e["table"], e["code"]) for e in result["tables_unreachable"]] == [("stuck", "PROBE_TIMEOUT")]
