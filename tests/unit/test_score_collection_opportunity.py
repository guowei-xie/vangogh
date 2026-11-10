from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = (
    REPO_ROOT
    / "plugins"
    / "codex"
    / "vangogh"
    / "scripts"
    / "score_collection_opportunity.py"
)


def load_module():
    spec = importlib.util.spec_from_file_location("score_collection_opportunity", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")


def test_simple_successful_query_does_not_prompt_in_balanced_mode(tmp_path: Path, mcp_prefix: str) -> None:
    mod = load_module()
    transcript = tmp_path / "transcript.jsonl"
    write_jsonl(
        transcript,
        [
            {"type": "user", "message": {"role": "user", "content": "查一下昨天 GMV"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": f"{mcp_prefix}run_template_sql"}]}},
            {"type": "assistant", "message": {"content": "昨天 GMV 为 100。"}},
        ],
    )

    result = mod.score(str(transcript), str(tmp_path))

    assert result.should_prompt is False
    assert result.candidate_hints == 0
    assert result.reason == "no-high-value-signal"


def test_repeated_failures_then_data_tool_prompts(tmp_path: Path, mcp_prefix: str) -> None:
    mod = load_module()
    transcript = tmp_path / "transcript.jsonl"
    write_jsonl(
        transcript,
        [
            {"type": "user", "message": {"role": "user", "content": "查复购率"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": f"{mcp_prefix}run_query"}]}},
            {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "字段不存在"}]}},
            {"type": "assistant", "message": {"content": "第一次失败：字段不存在"}},
            {"type": "assistant", "message": {"content": "第二次失败：表不存在"}},
            {"type": "assistant", "message": {"content": "修正 SQL 后成功。"}},
        ],
    )

    result = mod.score(str(transcript), str(tmp_path))

    assert result.should_prompt is True
    assert result.candidate_hints >= 1
    assert "repeated-tool-failure" in result.reason
    assert result.confidence == "high"


def test_user_preference_language_prompts(tmp_path: Path, mcp_prefix: str) -> None:
    mod = load_module()
    transcript = tmp_path / "transcript.jsonl"
    write_jsonl(
        transcript,
        [
            {"type": "user", "message": {"role": "user", "content": "以后默认按渠道维度看转化率"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": f"{mcp_prefix}run_template_sql"}]}},
        ],
    )

    result = mod.score(str(transcript), str(tmp_path), mode="quiet")

    assert result.should_prompt is True
    assert "user-stated-gap-or-preference" in result.reason


def test_quiet_mode_suppresses_medium_signal(tmp_path: Path, mcp_prefix: str) -> None:
    mod = load_module()
    transcript = tmp_path / "transcript.jsonl"
    write_jsonl(
        transcript,
        [
            {"type": "user", "message": {"role": "user", "content": "查 GMV"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": f"{mcp_prefix}run_query"}]}},
            {"type": "assistant", "message": {"content": "select channel, sum(gmv) from fact group by channel"}},
        ],
    )

    result = mod.score(str(transcript), str(tmp_path), mode="quiet")

    assert result.should_prompt is False
    assert result.reason == "quiet-no-strong-signal"


def test_eager_mode_prompts_for_any_data_tool_with_candidate_hint(tmp_path: Path, mcp_prefix: str) -> None:
    mod = load_module()
    transcript = tmp_path / "transcript.jsonl"
    write_jsonl(
        transcript,
        [
            {"type": "user", "message": {"role": "user", "content": "查一下昨天 GMV"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": f"{mcp_prefix}run_template_sql"}]}},
        ],
    )

    result = mod.score(str(transcript), str(tmp_path), mode="eager")

    assert result.should_prompt is True
    assert result.candidate_hints == 1
    assert result.reason == "eager-data-tool-use"


def test_marker_without_sensitive_payload_can_score(tmp_path: Path) -> None:
    mod = load_module()
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("", encoding="utf-8")
    marker = tmp_path / ".codex" / "vangogh" / "used-data-tool.jsonl"
    marker.parent.mkdir(parents=True)
    marker.write_text(
        json.dumps(
            {
                "ts": "2026-05-17T00:00:00Z",
                "tool": "run_query",
                "role_code": "ecom_ba_analyst",
                "source": "codex-shell-fallback",
                "trace_id": "abc",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    result = mod.score(str(transcript), str(tmp_path), mode="eager")

    assert result.should_prompt is True
    assert result.reason == "eager-data-tool-use"


def test_internal_error_5xx_triggers_infra_bug_signal(tmp_path: Path, mcp_prefix: str) -> None:
    """transcript 出现 INTERNAL_ERROR / HTTP 5xx 时，即使只一次也要触发 infra-bug-signal。"""
    mod = load_module()
    transcript = tmp_path / "transcript.jsonl"
    write_jsonl(
        transcript,
        [
            {"type": "user", "message": {"role": "user", "content": "查 GMV"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": f"{mcp_prefix}run_query"}]}},
            {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result",
                "content": '{"error":{"code":"INTERNAL_ERROR","message":"internal error","details":{"trace_id":"abc"}}}'}]}},
        ],
    )

    result = mod.score(str(transcript), str(tmp_path))

    assert result.should_prompt is True
    assert "infra-bug-signal" in result.reason
    assert result.confidence == "high"


