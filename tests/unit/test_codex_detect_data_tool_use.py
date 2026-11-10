from __future__ import annotations

import importlib.util
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "plugins" / "codex" / "vangogh" / "scripts" / "detect_data_tool_use.py"


def load_module():
    spec = importlib.util.spec_from_file_location("detect_data_tool_use", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")


def test_mcp_run_query_triggers_and_counts_user_turns(tmp_path: Path, mcp_prefix: str) -> None:
    mod = load_module()
    transcript = tmp_path / "transcript.jsonl"
    write_jsonl(
        transcript,
        [
            {"type": "user", "message": {"role": "user", "content": "查一下 GMV"}},
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": f"{mcp_prefix}run_query",
                        }
                    ]
                },
            },
            {
                "type": "user",
                "message": {"role": "user", "content": [{"type": "tool_result"}]},
            },
        ],
    )

    result = mod.detect(str(transcript), str(tmp_path))

    assert result.has_call is True
    assert result.user_turns == 1
    assert result.match_reason == "transcript:mcp:run_query"


def test_non_business_gateway_calls_do_not_trigger(tmp_path: Path, mcp_prefix: str) -> None:
    mod = load_module()
    transcript = tmp_path / "transcript.jsonl"
    write_jsonl(
        transcript,
        [
            {"type": "user", "message": {"role": "user", "content": "/vangogh doctor"}},
            {"tool_name": f"{mcp_prefix}list_role_packs"},
            {"name": f"{mcp_prefix}get_system_agent"},
            {"cmd": "curl http://gateway/healthz"},
        ],
    )

    result = mod.detect(str(transcript), str(tmp_path))

    assert result.has_call is False
    assert result.user_turns == 1
    assert result.match_reason == "none"


def test_fallback_marker_triggers(tmp_path: Path) -> None:
    mod = load_module()
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("", encoding="utf-8")
    marker = tmp_path / ".codex" / "vangogh" / "used-data-tool.jsonl"
    marker.parent.mkdir(parents=True)
    marker.write_text(
        json.dumps(
            {
                "ts": "2026-05-17T00:00:00Z",
                "tool": "run_template_sql",
                "role_code": "ecom_ba_analyst",
                "source": "codex-shell-fallback",
                "trace_id": "abc",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    result = mod.detect(str(transcript), str(tmp_path))

    assert result.has_call is True
    assert result.user_turns == 0
    assert result.match_reason == "marker:run_template_sql"
    # run_template_sql 属于取数子集，必须满足新增的取数必要条件
    assert result.has_query_call is True
    assert result.query_reason == "marker:run_template_sql"


def test_deferred_tools_delta_advertisement_does_not_trigger(tmp_path: Path) -> None:
    """Claude Code session-start 发的 ``attachment.deferred_tools_delta.addedNames``
    会把所有已注册的 MCP 工具名作为字符串列表广播一次。这是工具注册广播，**不是**
    tool_use 调用——detect 必须忽略，否则每个 vangogh 会话都会无中生有地 has_call=1。
    回归 2026-06-02 误判。"""
    mod = load_module()
    transcript = tmp_path / "transcript.jsonl"
    write_jsonl(
        transcript,
        [
            {"type": "user", "message": {"role": "user", "content": "/vangogh doctor"}},
            {
                "type": "attachment",
                "attachment": {
                    "type": "deferred_tools_delta",
                    "addedNames": [
                        "Bash",
                        "Read",
                        "mcp__plugin_vangogh_vangogh__describe_table",
                        "mcp__plugin_vangogh_vangogh__list_tables",
                        "mcp__plugin_vangogh_vangogh__run_query",
                        "mcp__plugin_vangogh_vangogh__run_template_sql",
                    ],
                },
            },
        ],
    )

    result = mod.detect(str(transcript), str(tmp_path))

    assert result.has_call is False, (
        "deferred_tools_delta.addedNames 是工具注册广播，detect 不得把它当成真实调用"
    )
    assert result.has_query_call is False
    assert result.match_reason == "none"


def test_describe_table_only_does_not_count_as_query(tmp_path: Path, mcp_prefix: str) -> None:
    """新增必要条件：本轮只调过 describe_table / list_tables 等元数据探查工具时，
    has_call=True 但 has_query_call=False，stop hook 不应触发 data-collector。"""
    mod = load_module()
    transcript = tmp_path / "transcript.jsonl"
    write_jsonl(
        transcript,
        [
            {"type": "user", "message": {"role": "user", "content": "看一下这张表结构"}},
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": f"{mcp_prefix}describe_table",
                        }
                    ]
                },
            },
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": f"{mcp_prefix}list_tables",
                        }
                    ]
                },
            },
        ],
    )

    result = mod.detect(str(transcript), str(tmp_path))

    assert result.has_call is True
    assert result.has_query_call is False, (
        "describe_table / list_tables 只是元数据探查，不算取数；"
        "stop.sh 必须靠 HAS_QUERY_CALL 把它们挡在 data-collector 触发条件之外"
    )
    assert result.match_reason.startswith("transcript:mcp:")
    assert result.query_reason == "none"


def test_marker_ignores_non_data_tools(tmp_path: Path) -> None:
    mod = load_module()
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("", encoding="utf-8")
    marker = tmp_path / ".codex" / "vangogh" / "used-data-tool.jsonl"
    marker.parent.mkdir(parents=True)
    marker.write_text(
        json.dumps(
            {
                "ts": "2026-05-17T00:00:00Z",
                "tool": "get_system_agent",
                "role_code": "ecom_ba_analyst",
                "source": "codex-shell-fallback",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    result = mod.detect(str(transcript), str(tmp_path))

    assert result.has_call is False
