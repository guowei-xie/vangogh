from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "plugins" / "codex" / "vangogh" / "scripts" / "collection_hint.py"


def load_module():
    spec = importlib.util.spec_from_file_location("collection_hint", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )


def test_repeated_failures_prompt(tmp_path: Path, mcp_prefix: str) -> None:
    mod = load_module()
    transcript = tmp_path / "transcript.jsonl"
    write_jsonl(
        transcript,
        [
            {"type": "user", "message": {"role": "user", "content": "查 GMV"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": f"{mcp_prefix}run_query"}]}},
            {"type": "assistant", "message": {"content": "第一次失败：字段不存在"}},
            {"type": "assistant", "message": {"content": "第二次失败：表不存在"}},
        ],
    )

    assert mod.main.__module__ == "collection_hint"
    detector = mod._load_sibling("detect_data_tool_use")
    scorer = mod._load_sibling("score_collection_opportunity")
    detection = detector.detect(str(transcript), str(tmp_path))
    score = scorer.score(str(transcript), str(tmp_path))

    assert detection.has_call is True
    assert score.should_prompt is True
    assert "repeated-tool-failure" in score.reason
    assert "是否现在整理 data-collector 候选" in mod.build_prompt(score.candidate_hints, score.reason)


def test_simple_success_does_not_prompt_in_balanced_mode(tmp_path: Path, mcp_prefix: str) -> None:
    mod = load_module()
    transcript = tmp_path / "transcript.jsonl"
    write_jsonl(
        transcript,
        [
            {"type": "user", "message": {"role": "user", "content": "查昨天 GMV"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": f"{mcp_prefix}run_template_sql"}]}},
            {"type": "assistant", "message": {"content": "昨天 GMV 为 100。"}},
        ],
    )

    detector = mod._load_sibling("detect_data_tool_use")
    scorer = mod._load_sibling("score_collection_opportunity")
    detection = detector.detect(str(transcript), str(tmp_path))
    score = scorer.score(str(transcript), str(tmp_path))

    assert detection.has_call is True
    assert score.should_prompt is False


def test_fallback_marker_with_handwritten_sql_prompts(tmp_path: Path) -> None:
    mod = load_module()
    transcript = tmp_path / "transcript.jsonl"
    write_jsonl(
        transcript,
        [{"type": "assistant", "message": {"content": "select channel, sum(gmv) from fact group by channel"}}],
    )
    marker = tmp_path / ".codex" / "vangogh" / "used-data-tool.jsonl"
    marker.parent.mkdir(parents=True)
    marker.write_text(
        json.dumps(
            {
                "ts": "2026-05-17T00:00:00Z",
                "tool": "run_query",
                "role_code": "ecom_ops_analyst",
                "source": "codex-shell-fallback",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    scorer = mod._load_sibling("score_collection_opportunity")
    score = scorer.score(str(transcript), str(tmp_path))

    assert score.should_prompt is True
    assert "handwritten-sql-candidate" in score.reason


def test_no_data_tool_does_not_prompt(tmp_path: Path) -> None:
    mod = load_module()
    transcript = tmp_path / "transcript.jsonl"
    write_jsonl(transcript, [{"type": "user", "message": {"role": "user", "content": "你好"}}])

    detector = mod._load_sibling("detect_data_tool_use")
    scorer = mod._load_sibling("score_collection_opportunity")
    detection = detector.detect(str(transcript), str(tmp_path))
    score = scorer.score(str(transcript), str(tmp_path))

    assert detection.has_call is False
    assert score.should_prompt is False
