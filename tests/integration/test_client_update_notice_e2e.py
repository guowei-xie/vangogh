"""客户端更新提示端到端：走真实路由，只有 JSON-RPC 的 tools/call 带提示，REST 通道不带。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from vangogh.common.config import AppConfig
from vangogh.gateway import client_update, rate_limit
from vangogh.gateway.rate_limit import BurstLimiter

OLD = {"X-Vangogh-Client": "vangogh-claude-code/0.1.16"}
NEW = {"X-Vangogh-Client": "vangogh-claude-code/0.1.18"}
MARK = "[vangogh 客户端更新提示]"
# 握手下发的使用说明里本来就提到提示的标题，所以协议方法按提示正文里才有的句子判断
NOTICE_BODY = "本机的 vangogh 插件是"
# 参数不合法：走完整的工具调用路径（返回 BAD_REQUEST 工具错误），不碰数据库
CALL = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "run_query", "arguments": {}}}


@pytest.fixture(autouse=True)
def _published(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = tmp_path / "download" / "claude-plugin"
    base.mkdir(parents=True)
    (base / "plugin-version.json").write_text(json.dumps({"version": "0.1.18"}), encoding="utf-8")
    cfg = AppConfig.model_validate({"server": {"static_dir": str(tmp_path)}})
    monkeypatch.setattr(client_update, "get_config", lambda: cfg)
    monkeypatch.setattr(rate_limit, "_mcp", BurstLimiter())
    client_update._published_cache.clear()


def _without_trace_id(value):
    if isinstance(value, dict):
        return {k: _without_trace_id(v) for k, v in value.items() if k != "trace_id"}
    return value


def test_outdated_client_gets_notice_before_the_result(authed_client) -> None:
    old = authed_client.post("/mcp/v1", json=CALL, headers=OLD).json()["result"]["content"]
    assert len(old) == 2 and old[0]["text"].startswith(MARK)
    assert "error" in json.loads(old[1]["text"])

    new = authed_client.post("/mcp/v1", json=CALL, headers=NEW).json()["result"]["content"]
    assert len(new) == 1 and MARK not in new[0]["text"]
    # 去掉每次请求都不同的 trace_id 后，原结果块逐字相同
    assert _without_trace_id(json.loads(old[1]["text"])) == _without_trace_id(json.loads(new[0]["text"]))


def test_handshake_and_tool_list_are_not_touched(authed_client) -> None:
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
    assert NOTICE_BODY not in authed_client.post("/mcp/v1", json=init, headers=OLD).text
    listing = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    assert NOTICE_BODY not in authed_client.post("/mcp/v1", json=listing, headers=OLD).text


def test_rest_channel_never_carries_notice(authed_client) -> None:
    old = authed_client.post("/mcp/v1/run_query", json={}, headers=OLD)
    new = authed_client.post("/mcp/v1/run_query", json={}, headers=NEW)
    assert MARK not in old.text
    assert old.status_code == new.status_code and set(old.json()) == set(new.json())
