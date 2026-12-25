"""客户端版本落后时，网关在 MCP 工具返回前面附带的「有新版本」提示。

锁定的行为：
1. 只有请求头里的插件版本确实低于已发布版本才提示；同版、更高版、版本号解析不了、
   渠道不认识、发布清单缺失、开关关闭都不提示（宁可漏提，不误提）。
2. 提示是 content 里的第一个文本块，原结果块逐字不变；工具报错时也带。
3. 两个渠道的更新方法各说各的。
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel

from vangogh.common.auth import TokenCtx
from vangogh.common.config import AppConfig
from vangogh.common.errors import VangoghError
from vangogh.gateway import client_update
from vangogh.gateway.mcp_handlers import TOOL_REGISTRY
from vangogh.gateway.mcp_jsonrpc import _handle_tools_call
from vangogh.gateway.registry import ToolDef
from vangogh.gateway.request_meta import current_request_meta

MARK = "[vangogh 客户端更新提示]"


class _EmptyReq(BaseModel):
    pass


def _request(client: str | None) -> Any:
    headers = {"user-agent": "pytest"}
    if client is not None:
        headers["X-Vangogh-Client"] = client
    return SimpleNamespace(state=SimpleNamespace(trace_id="trace-test"), headers=headers)


@pytest.fixture
def published(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """临时 static 目录 + 可改的配置；返回写发布清单的函数。"""
    cfg = AppConfig.model_validate({
        "server": {"static_dir": str(tmp_path), "gateway_url": "https://gw.example/vangogh/"},
    })
    monkeypatch.setattr(client_update, "get_config", lambda: cfg)
    client_update._published_cache.clear()

    def write(channel_dir: str, version: str) -> Path:
        base = tmp_path / "download" / channel_dir
        base.mkdir(parents=True, exist_ok=True)
        path = base / "plugin-version.json"
        path.write_text(json.dumps({"version": version, "sha256": "x"}), encoding="utf-8")
        return path

    write.cfg = cfg  # type: ignore[attr-defined]
    return write


def test_outdated_claude_code_gets_notice(published) -> None:
    published("claude-plugin", "0.1.18")
    notice = client_update.update_notice(_request("vangogh-claude-code/0.1.16"))
    assert notice and notice.startswith(MARK)
    assert "0.1.16" in notice and "0.1.18" in notice
    assert "vangogh:update" in notice and "完全退出并重新打开 Claude Code" in notice
    assert "先继续" in notice and "不要再提更新" in notice


def test_outdated_codex_is_told_to_reinstall(published) -> None:
    published("codex-plugin", "0.2.10")
    notice = client_update.update_notice(_request("vangogh-codex/0.2.9"))
    assert notice and "重新安装" in notice and "重启 Codex" in notice
    assert "https://gw.example/vangogh/download/codex-plugin/INSTALL.md" in notice
    assert "vangogh:update" not in notice
    # 一键安装命令对任何旧版本都有效（旧客户端没有 update --apply）
    base = "https://gw.example/vangogh/download/codex-plugin"
    assert f'sh -c "$(curl -fsSL {base}/install-codex.sh)"' in notice
    assert f"irm {base}/install-codex.ps1 | iex" in notice
    assert "重新审阅" in notice


def test_codex_notice_falls_back_without_gateway_url(published, monkeypatch) -> None:
    published("codex-plugin", "0.2.10")
    monkeypatch.setattr(client_update, "_codex_how", lambda: None)
    notice = client_update.update_notice(_request("vangogh-codex/0.2.9"))
    assert notice and "按安装说明重新安装" in notice and "install-codex" not in notice


def test_numeric_order_not_string_order(published) -> None:
    published("claude-plugin", "0.1.9")
    assert client_update.update_notice(_request("vangogh-claude-code/0.1.10")) is None
    published("claude-plugin", "0.1.10")
    client_update._published_cache.clear()
    assert client_update.update_notice(_request("vangogh-claude-code/0.1.9"))


@pytest.mark.parametrize("client", [
    "vangogh-claude-code/0.1.18",      # 同版
    "vangogh-claude-code/0.2.0",       # 比发布的还新（本地开发版）
    "vangogh-claude-code/unknown",     # 版本号读不到
    "vangogh-claude-code/0.1.16-rc1",  # 解析不了的版本号
    "vangogh-openclaw/0.1.0",          # 不认识的渠道
    "vangogh-skill-vangogh-operate/0.1.0",  # 有发布物但不是会话客户端
    "curl/8.0",
    None,
])
def test_no_notice_when_not_clearly_outdated(published, client) -> None:
    published("claude-plugin", "0.1.18")
    published("skill-vangogh-operate", "9.9.9")
    assert client_update.update_notice(_request(client)) is None


def test_no_notice_without_manifest_or_with_broken_manifest(published) -> None:
    assert client_update.update_notice(_request("vangogh-claude-code/0.1.16")) is None
    path = published("claude-plugin", "0.1.18")
    path.write_text("{not json", encoding="utf-8")
    assert client_update.update_notice(_request("vangogh-claude-code/0.1.16")) is None


def test_switches(published) -> None:
    published("claude-plugin", "0.1.18")
    published("codex-plugin", "0.2.10")
    published.cfg.client_update.notice_channels = "claude-code"
    assert client_update.update_notice(_request("vangogh-claude-code/0.1.16"))
    assert client_update.update_notice(_request("vangogh-codex/0.2.9")) is None
    published.cfg.client_update.notice_enabled = False
    assert client_update.update_notice(_request("vangogh-claude-code/0.1.16")) is None


def test_rebuilt_release_is_picked_up(published) -> None:
    published("claude-plugin", "0.1.16")
    assert client_update.update_notice(_request("vangogh-claude-code/0.1.16")) is None
    published("claude-plugin", "0.1.100")  # 文件大小变了，缓存失效
    assert client_update.update_notice(_request("vangogh-claude-code/0.1.16"))


async def _call(monkeypatch: pytest.MonkeyPatch, handler, client: str | None) -> dict[str, Any]:
    name = "test_fake_tool"
    monkeypatch.setitem(TOOL_REGISTRY, name, ToolDef(
        name=name, description="fake", req_model=_EmptyReq, handler=handler,
    ))
    resp = await _handle_tools_call(
        request=_request(client), req_id=1, params={"name": name, "arguments": {}},
        ctx=TokenCtx(token_id=1, token_hash="hash", user_label="t", role_pack_ids=frozenset()),
        session=None, modern=False,
    )
    return json.loads(resp.body)["result"]


@pytest.mark.asyncio
async def test_notice_is_first_block_and_result_untouched(published, monkeypatch) -> None:
    published("claude-plugin", "0.1.18")

    async def handler(session, ctx, req):
        return [{"role": "a"}]  # list 结果：不能靠往 dict 里塞字段来带提示

    old = await _call(monkeypatch, handler, "vangogh-claude-code/0.1.16")
    assert old["isError"] is False and len(old["content"]) == 2
    assert old["content"][0]["text"].startswith(MARK)
    assert json.loads(old["content"][1]["text"]) == [{"role": "a"}]
    assert current_request_meta().get("update_notice") is True

    new = await _call(monkeypatch, handler, "vangogh-claude-code/0.1.18")
    assert new["content"] == [old["content"][1]]


@pytest.mark.asyncio
async def test_tool_error_also_carries_notice(published, monkeypatch) -> None:
    published("claude-plugin", "0.1.18")

    async def handler(session, ctx, req):
        raise VangoghError("boom")

    result = await _call(monkeypatch, handler, "vangogh-claude-code/0.1.16")
    assert result["isError"] is True and len(result["content"]) == 2
    assert result["content"][0]["text"].startswith(MARK)
    assert "error" in json.loads(result["content"][1]["text"])


@pytest.mark.asyncio
async def test_notice_failure_never_breaks_the_tool(published, monkeypatch) -> None:
    from vangogh.gateway import mcp_jsonrpc

    def explode(request):
        raise RuntimeError("manifest on fire")

    monkeypatch.setattr(mcp_jsonrpc, "update_notice", explode)

    async def handler(session, ctx, req):
        return {"ok": 1}

    result = await _call(monkeypatch, handler, "vangogh-claude-code/0.1.16")
    assert result["isError"] is False and len(result["content"]) == 1
