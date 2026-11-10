#!/usr/bin/env python3
"""Suggest whether Codex should offer data-collector after an ask turn."""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path
from typing import Any

# Windows 兼容层（UTF-8 I/O + BOM 容忍）
_HERE = __import__("pathlib").Path(__file__).resolve().parent
for _shared in (
    _HERE / "_shared",
    _HERE.parent.parent.parent.parent / "plugins" / "_shared",
):
    if (_shared / "windows_compat.py").is_file():
        __import__("sys").path.insert(0, str(_shared))
        break
try:
    from windows_compat import force_utf8_io  # type: ignore
except Exception:  # noqa: BLE001
    def force_utf8_io() -> None:  # type: ignore[no-redef]
        return


def _load_sibling(module_name: str) -> Any:
    script_dir = Path(__file__).resolve().parent
    path = script_dir / f"{module_name}.py"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载脚本: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _emit_kv(key: str, value: object) -> None:
    text = str(value).replace("\n", " ").strip()
    print(f"{key}={text}")


def build_prompt(candidate_hints: int, reason: str) -> str:
    return (
        f"本轮发现 {candidate_hints} 条可沉淀经验或问题（{reason}）。"
        "是否现在整理 data-collector 候选？默认不整理。"
    )


def main() -> int:
    force_utf8_io()
    parser = argparse.ArgumentParser()
    parser.add_argument("transcript_path")
    parser.add_argument("project_dir")
    parser.add_argument("--marker-path", default=None)
    parser.add_argument("--mode", default="balanced")
    args = parser.parse_args()

    detector = _load_sibling("detect_data_tool_use")
    scorer = _load_sibling("score_collection_opportunity")
    detection = detector.detect(args.transcript_path, args.project_dir, args.marker_path)
    score = scorer.score(args.transcript_path, args.project_dir, args.marker_path, args.mode)

    should_prompt = bool(detection.has_call and score.should_prompt and score.candidate_hints > 0)
    _emit_kv("HAS_CALL", 1 if detection.has_call else 0)
    _emit_kv("MATCH_REASON", detection.match_reason)
    _emit_kv("SHOULD_PROMPT", 1 if should_prompt else 0)
    _emit_kv("CANDIDATE_HINTS", score.candidate_hints if should_prompt else 0)
    _emit_kv("REASON", score.reason)
    _emit_kv("CONFIDENCE", score.confidence)
    if should_prompt:
        _emit_kv("PROMPT", build_prompt(score.candidate_hints, score.reason))
    else:
        _emit_kv("PROMPT", "")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
