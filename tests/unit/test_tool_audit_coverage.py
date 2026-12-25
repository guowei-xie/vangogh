"""工具埋点覆盖率守护。

历史问题：18 个 MCP 工具里只有 run_query / run_template_sql / submit_feedback
写审计，会话启动打的 list_role_packs / get_role_pack / get_system_agent 一条
记录都没有，导致「活跃用户」只能等同于「取数用户」。修复方式是在两条 transport
的统一入口包一层 ``invoke_tool``，由 ``ToolDef.self_audited`` 决定跳过谁。

本测试锁死两件事：
1. 注册表里每个工具（``self_audited`` 的除外）经 invoke_tool 后都落一条审计；
2. ``self_audited=True`` 的工具**不**被包装层重复写——重复计数会让调用量、
   成功率、耗时口径全部翻倍。

第 3 个测试直接扫源码，守的是反方向：某个 handler 自己调了 write_audit，却忘了
在 ToolDef 上标 self_audited。这条不能用桩 handler 测（桩把真实实现换掉了）。
"""
from __future__ import annotations

import inspect

import pytest
from pydantic import BaseModel

from tests.unit.fake_db import FakeSession
from vangogh.common.auth import TokenCtx
from vangogh.common.config import get_config, reset_config_cache
from vangogh.common.errors import InternalError, VangoghError
from vangogh.common.models import AuditLog
from vangogh.gateway import mcp_handlers, tool_audit
from vangogh.gateway.mcp_handlers import TOOL_REGISTRY
from vangogh.gateway.registry import ToolDef
from vangogh.gateway.request_meta import set_request_meta


class _Req(BaseModel):
    role_code: str | None = None


def _ctx() -> TokenCtx:
    return TokenCtx(
        token_id=1, token_hash="h" * 64, user_label="tester", role_pack_ids=frozenset()
    )


def _tool(name: str, handler, *, self_audited: bool = False) -> ToolDef:
    return ToolDef(
        name=name,
        description="x",
        req_model=_Req,
        handler=handler,
        self_audited=self_audited,
    )


async def _ok_handler(_s, _c, _r):
    return {"ok": True}


def _audit_rows(session: FakeSession) -> list[AuditLog]:
    return [r for r in session.added if isinstance(r, AuditLog)]


async def test_every_registered_tool_is_audited_or_self_audited():
    """注册表里不该存在"既不被包装层审计、也没标 self_audited"的工具。"""
    for name, td in TOOL_REGISTRY.items():
        session = FakeSession()
        await tool_audit.invoke_tool(
            session,
            _ctx(),
            _tool(name, _ok_handler, self_audited=td.self_audited),
            _Req()
        )
        rows = _audit_rows(session)
        if td.self_audited:
            assert not rows, f"{name} 已标 self_audited，包装层不应重复写"
        else:
            assert len(rows) == 1, f"{name} 未落审计"
            assert rows[0].tool == name


def test_self_audited_flag_matches_handlers_that_write_audit():
    """handler 自己写审计 ⇔ ToolDef 标了 self_audited。

    源码扫描而非桩调用：新增工具时若 handler 走了 write_audit / run_guarded_select
    却忘了标 self_audited，同一次调用会落两条记录，这里直接红。
    """
    # 直接写审计的两个出口；handler 可能隔一两层辅助函数才走到它们
    audit_sinks = ("write_audit", "run_guarded_select")
    helpers = {
        n: f
        for n, f in vars(mcp_handlers).items()
        if inspect.isfunction(f) and f.__module__ == mcp_handlers.__name__
    }

    def reaches_audit(fn, depth: int = 3) -> bool:
        src = inspect.getsource(fn)
        if any(sink in src for sink in audit_sinks):
            return True
        if depth <= 0:
            return False
        return any(
            reaches_audit(h, depth - 1)
            for n, h in helpers.items()
            if n in src and h is not fn
        )

    for name, td in TOOL_REGISTRY.items():
        writes = reaches_audit(td.handler)
        assert writes == td.self_audited, (
            f"{name}: handler {'写了' if writes else '没写'}审计，"
            f"但 self_audited={td.self_audited}"
        )


async def test_audit_row_carries_role_code_and_transport():
    # 通道由入口写进 request_meta，write_audit 统一并入 details
    set_request_meta(transport="jsonrpc")
    session = FakeSession()
    await tool_audit.invoke_tool(
        session,
        _ctx(),
        _tool("list_tables", _ok_handler),
        _Req(role_code="ecom-ops-analyst")
    )
    (row,) = _audit_rows(session)
    assert row.role_code == "ecom-ops-analyst"
    assert row.ok == 1
    assert row.details == {"transport": "jsonrpc"}


async def test_failed_call_is_audited_with_err_code_and_reraises():
    async def boom(_s, _c, _r):
        raise VangoghError("FORBIDDEN_TABLE", "no", 403)

    session = FakeSession()
    with pytest.raises(VangoghError):
        await tool_audit.invoke_tool(
            session, _ctx(), _tool("describe_table", boom), _Req()
        )
    (row,) = _audit_rows(session)
    assert row.ok == 0
    assert row.err_code == "FORBIDDEN_TABLE"


async def test_unexpected_exception_is_audited_and_reraises():
    async def boom(_s, _c, _r):
        raise RuntimeError("kaboom")

    session = FakeSession()
    with pytest.raises(InternalError) as ei:
        await tool_audit.invoke_tool(
            session, _ctx(), _tool("list_tables", boom), _Req()
        )
    (row,) = _audit_rows(session)
    assert row.ok == 0
    assert row.err_code == "INTERNAL_ERROR"
    assert isinstance(ei.value.__cause__, RuntimeError)  # 原异常保留在链上供日志排查


async def test_audit_write_failure_never_breaks_the_tool_call():
    """埋点是旁路能力：写审计炸了也必须把 handler 的结果原样返回。"""

    class ExplodingSession(FakeSession):
        def add(self, obj):  # noqa: D102
            raise RuntimeError("db down")

    result = await tool_audit.invoke_tool(
        ExplodingSession(), _ctx(), _tool("list_tables", _ok_handler), _Req()
    )
    assert result == {"ok": True}


async def test_log_all_tools_switch_disables_wrapper_audit(monkeypatch):
    """配置关掉后退回旧行为：只有自审计工具落库，其余不写。"""
    reset_config_cache()
    cfg = get_config()
    monkeypatch.setattr(cfg.audit, "log_all_tools", False)
    session = FakeSession()
    await tool_audit.invoke_tool(
        session, _ctx(), _tool("list_tables", _ok_handler), _Req()
    )
    assert not _audit_rows(session)
