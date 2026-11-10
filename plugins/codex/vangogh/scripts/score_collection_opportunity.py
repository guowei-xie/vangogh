#!/usr/bin/env python3
"""Score whether data-collector should interrupt after a data-tool turn.

This script is intentionally heuristic and privacy-light: it reads the local
transcript and marker, then emits only compact signal names and counts. It does
not persist SQL, tool results, tokens, gateway hosts, or business rows.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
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

# 共享识别规则：本插件唯一定义 MCP 工具名前缀正则的地方。
# 源码仓库里位于 plugins/_shared/，构建时会同步复制到本目录下的 _shared/。
_HERE = Path(__file__).resolve().parent
_SHARED_CANDIDATES = (
    _HERE / "_shared",                                              # 部署后由构建脚本同步
    _HERE.parent.parent.parent.parent / "plugins" / "_shared",      # 源码仓库 dev/test
)
for _shared in _SHARED_CANDIDATES:
    if (_shared / "vangogh_mcp_naming.py").is_file():
        sys.path.insert(0, str(_shared))
        break

from vangogh_mcp_naming import (  # noqa: E402
    DATA_TOOLS,
    iter_vangogh_tool_matches,
    parse_vangogh_tool,
)
EXPLICIT_COLLECT_RE = re.compile(
    r"(整理反馈|收集问题|反馈收集|候选变更|data-collector|/vangogh\s+collect|collector)",
    re.IGNORECASE,
)
STRONG_USER_RE = re.compile(
    r"(口径不[对准]|口径有误|缺字段|字段不存在|表描述不[对准]|指标不[对准]|"
    r"以后默认|下次默认|默认按|记住|偏好|沉淀|补一个模板|做成模板|加到模板)",
    re.IGNORECASE,
)
FAILURE_RE = re.compile(
    r"(error|exception|traceback|failed|failure|invalid|unknown|not found|"
    r"不存在|报错|失败|无效|未知|缺少|找不到|字段.*不存在|表.*不存在|权限不足)",
    re.IGNORECASE,
)
HAND_WRITTEN_SQL_RE = re.compile(
    r"\b(select|with)\b[\s\S]{0,200}\b(from|join|where|group\s+by)\b",
    re.IGNORECASE,
)
REPEATABLE_ANALYSIS_RE = re.compile(
    r"(按渠道|渠道维度|按品类|品类维度|按城市|城市维度|时间窗|近[0-9一二三四五六七八九十]+[天周月]|"
    r"转化率|复购|留存|GMV|客单价|收入|漏斗|同比|环比)",
    re.IGNORECASE,
)

# 基建/网关故障信号：覆盖 INTERNAL_ERROR / BUSINESS_DB_UNAVAILABLE / 5xx HTTP code 等
INFRA_BUG_RE = re.compile(
    r"(INTERNAL_ERROR|BUSINESS_DB_UNAVAILABLE|QUERY_TIMEOUT|RATE_LIMITED|"
    r"HTTP[\s/]?5\d\d|\"http_status\":\s*5\d\d|"
    r"\"code\":\s*\"INTERNAL_ERROR\")",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ScoreResult:
    should_prompt: bool
    candidate_hints: int
    reason: str
    confidence: str


def _iter_strings(obj: Any) -> list[str]:
    strings: list[str] = []
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, str):
            strings.append(cur)
        elif isinstance(cur, dict):
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return strings


def _is_real_user_turn(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
    if obj.get("type") != "user" and msg.get("role") != "user":
        return False
    content = msg.get("content")
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        if any(isinstance(block, dict) and block.get("type") == "tool_result" for block in content):
            return False
        return bool(content)
    return False


def _find_data_tool(obj: Any) -> str | None:
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            server = cur.get("server")
            for key in ("tool_name", "name", "recipient_name"):
                value = cur.get(key)
                if not isinstance(value, str):
                    continue
                tool = parse_vangogh_tool(value)
                if tool in DATA_TOOLS:
                    return tool
                if value in DATA_TOOLS and server == "vangogh":
                    return value
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
        elif isinstance(cur, str):
            for tool in iter_vangogh_tool_matches(cur):
                if tool in DATA_TOOLS:
                    return tool
            if "gateway_tool.py" in cur:
                for tool in DATA_TOOLS:
                    if f" {tool} " in f" {cur} " or f"/mcp/v1/{tool}" in cur:
                        return tool
    return None


def _marker_data_tools(marker_path: Path) -> list[str]:
    if not marker_path.is_file():
        return []
    tools: list[str] = []
    try:
        lines = marker_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    for line in lines[-200:]:
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("source") == "codex-shell-fallback" and obj.get("tool") in DATA_TOOLS:
            tools.append(str(obj["tool"]))
    return tools


def _read_transcript(path: Path) -> tuple[list[Any], list[str], list[str], list[str]]:
    rows: list[Any] = []
    user_texts: list[str] = []
    all_texts: list[str] = []
    data_tools: list[str] = []
    if not path.is_file():
        return rows, user_texts, all_texts, data_tools

    try:
        raw_lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return rows, user_texts, all_texts, data_tools

    for raw_line in raw_lines:
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            all_texts.append(line)
            for tool in iter_vangogh_tool_matches(line):
                if tool in DATA_TOOLS:
                    data_tools.append(tool)
            if "gateway_tool.py" in line:
                for tool in DATA_TOOLS:
                    if f" {tool} " in f" {line} ":
                        data_tools.append(tool)
            continue
        rows.append(obj)
        strings = _iter_strings(obj)
        all_texts.extend(strings)
        if _is_real_user_turn(obj):
            user_texts.extend(strings)
        tool = _find_data_tool(obj)
        if tool:
            data_tools.append(tool)
    return rows, user_texts, all_texts, data_tools


def score(transcript_path: str, project_dir: str, marker_path: str | None = None, mode: str = "balanced") -> ScoreResult:
    mode = mode if mode in {"quiet", "balanced", "eager"} else "balanced"
    project = Path(project_dir)
    marker = Path(marker_path) if marker_path else project / ".codex" / "vangogh" / "used-data-tool.jsonl"
    _, user_texts, all_texts, data_tools = _read_transcript(Path(transcript_path))
    data_tools.extend(_marker_data_tools(marker))

    if not data_tools:
        return ScoreResult(False, 0, "no-data-tool", "low")

    user_text = "\n".join(user_texts[-20:])
    all_text = "\n".join(all_texts[-200:])
    reasons: list[str] = []
    strong_reasons: list[str] = []

    if EXPLICIT_COLLECT_RE.search(user_text):
        strong_reasons.append("explicit-collect-intent")
    if STRONG_USER_RE.search(user_text):
        strong_reasons.append("user-stated-gap-or-preference")

    failure_hits = len(FAILURE_RE.findall(all_text))
    if failure_hits >= 2:
        strong_reasons.append("repeated-tool-failure")

    # 网关 5xx / INTERNAL_ERROR：infra_bug 强信号，单次也触发
    if INFRA_BUG_RE.search(all_text):
        strong_reasons.append("infra-bug-signal")

    handwritten_sql_count = len(HAND_WRITTEN_SQL_RE.findall(all_text))
    if handwritten_sql_count >= 1 and any(tool == "run_query" for tool in data_tools):
        reasons.append("handwritten-sql-candidate")

    repeated_terms = REPEATABLE_ANALYSIS_RE.findall(user_text)
    normalized_terms = [term.lower() for term in repeated_terms]
    if len(normalized_terms) >= 2 and len(set(normalized_terms)) < len(normalized_terms):
        reasons.append("repeated-analysis-pattern")

    if strong_reasons:
        count = min(5, len(set(strong_reasons + reasons)) or 1)
        return ScoreResult(True, count, ",".join(dict.fromkeys(strong_reasons + reasons)), "high")

    if mode == "quiet":
        return ScoreResult(False, 0, "quiet-no-strong-signal", "low")

    if reasons:
        count = min(5, len(set(reasons)))
        confidence = "medium" if mode == "balanced" else "high"
        return ScoreResult(True, count, ",".join(dict.fromkeys(reasons)), confidence)

    if mode == "eager":
        return ScoreResult(True, 1, "eager-data-tool-use", "low")

    return ScoreResult(False, 0, "no-high-value-signal", "low")


def main() -> int:
    force_utf8_io()
    parser = argparse.ArgumentParser()
    parser.add_argument("transcript_path")
    parser.add_argument("project_dir")
    parser.add_argument("--marker-path", default=None)
    parser.add_argument("--mode", default="balanced")
    args = parser.parse_args()

    result = score(args.transcript_path, args.project_dir, args.marker_path, args.mode)
    print(f"SHOULD_PROMPT={1 if result.should_prompt else 0}")
    print(f"CANDIDATE_HINTS={result.candidate_hints}")
    print(f"REASON={result.reason}")
    print(f"CONFIDENCE={result.confidence}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
