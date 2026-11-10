#!/usr/bin/env python3
"""Detect whether a Codex transcript used vangogh business data tools."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, NamedTuple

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
    QUERY_TOOLS,
    iter_vangogh_tool_matches,
    parse_vangogh_tool,
)

VANGOGH_SERVERS = {"vangogh"}
HELPER_NAME = "gateway_tool.py"


class DetectionResult(NamedTuple):
    has_call: bool
    has_query_call: bool
    user_turns: int
    match_reason: str
    query_reason: str


def _is_synthetic_command_marker(text: str) -> bool:
    """Filter out CLI-injected slash-command markers (e.g. bare `/clear`) so
    they don't satisfy MIN_TURNS just by being typed. Commands that carry real
    args still count as a real turn."""
    stripped = text.lstrip()
    if not stripped.startswith("<"):
        return False
    head = stripped[:200]
    if "<command-args>" in head:
        import re
        m = re.search(r"<command-args>(.*?)</command-args>", stripped, flags=re.DOTALL)
        if m and m.group(1).strip():
            return False
        return True
    return head.startswith("<command-name>") or head.startswith("<command-message>")


def is_real_user_turn(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
    if obj.get("type") != "user" and msg.get("role") != "user":
        return False

    # Some clients (Claude Code) tag CLI-injected synthetic messages with
    # isMeta=True. No-op on transcripts that don't carry this field.
    if obj.get("isMeta") is True:
        return False

    content = msg.get("content")
    if isinstance(content, str):
        stripped = content.strip()
        if not stripped:
            return False
        if _is_synthetic_command_marker(stripped):
            return False
        return True
    if isinstance(content, list):
        if any(isinstance(block, dict) and block.get("type") == "tool_result" for block in content):
            return False
        text_parts = [
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        combined = "\n".join(p for p in text_parts if p).strip()
        if combined and _is_synthetic_command_marker(combined):
            return False
        return bool(content)
    return False


def _iter_values(obj: Any) -> list[Any]:
    if isinstance(obj, dict):
        return list(obj.values())
    if isinstance(obj, list):
        return list(obj)
    return []


def detect_data_tool_in_obj(obj: Any, target: frozenset[str] = DATA_TOOLS) -> str | None:
    """Walk the JSONL tree and match data-tool references only inside real
    ``type == "tool_use"`` blocks. Strings outside tool_use blocks (notably the
    session-start ``deferred_tools_delta.addedNames`` registry broadcast) are
    ignored to avoid false positives."""
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            if cur.get("type") == "tool_use":
                reason = _scan_tool_use_block(cur, target)
                if reason:
                    return reason
            else:
                stack.extend(_iter_values(cur))
        elif isinstance(cur, list):
            stack.extend(cur)
    return None


def _scan_tool_use_block(block: Any, target: frozenset[str]) -> str | None:
    """Deep scan a known tool_use subtree (matches name fields and any string
    payload, e.g. ``input.command`` containing the shell-helper invocation)."""
    stack = [block]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            names = [
                cur.get("tool_name"),
                cur.get("name"),
                cur.get("recipient_name"),
                cur.get("server"),
            ]
            server = cur.get("server")
            for value in names:
                if not isinstance(value, str):
                    continue
                mcp_tool = parse_vangogh_tool(value)
                if mcp_tool in target:
                    return f"transcript:mcp:{mcp_tool}"
                if value in target and server in VANGOGH_SERVERS:
                    return f"transcript:mcp:{value}"

            for value in cur.values():
                if isinstance(value, str):
                    reason = detect_data_tool_in_text(value, target)
                    if reason:
                        return reason
            stack.extend(_iter_values(cur))
        elif isinstance(cur, list):
            stack.extend(cur)
        elif isinstance(cur, str):
            reason = detect_data_tool_in_text(cur, target)
            if reason:
                return reason
    return None


def detect_data_tool_in_text(text: str, target: frozenset[str] = DATA_TOOLS) -> str | None:
    for tool in iter_vangogh_tool_matches(text):
        if tool in target:
            return f"transcript:mcp:{tool}"
    if HELPER_NAME in text:
        for tool in target:
            if (
                f" {tool} " in f" {text} "
                or f"/mcp/v1/{tool}" in text
                or f"\"tool\":\"{tool}\"" in text
                or f'"tool": "{tool}"' in text
            ):
                return f"transcript:helper:{tool}"
    return None


def detect_marker(marker_path: Path, target: frozenset[str] = DATA_TOOLS) -> str | None:
    if not marker_path.is_file():
        return None
    try:
        lines = marker_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return None
    for line in reversed(lines[-200:]):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        tool = obj.get("tool")
        source = obj.get("source")
        if tool in target and source == "codex-shell-fallback":
            return f"marker:{tool}"
    return None


def detect(transcript_path: str, project_dir: str, marker_path: str | None = None) -> DetectionResult:
    transcript = Path(transcript_path)
    project = Path(project_dir)
    marker = Path(marker_path) if marker_path else project / ".codex" / "vangogh" / "used-data-tool.jsonl"

    user_turns = 0
    reason = detect_marker(marker, DATA_TOOLS)
    query_reason = detect_marker(marker, QUERY_TOOLS)

    if transcript.is_file():
        try:
            with transcript.open("r", encoding="utf-8", errors="ignore") as fp:
                for raw_line in fp:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        if reason is None:
                            reason = detect_data_tool_in_text(line, DATA_TOOLS)
                        if query_reason is None:
                            query_reason = detect_data_tool_in_text(line, QUERY_TOOLS)
                        continue
                    if is_real_user_turn(obj):
                        user_turns += 1
                    if reason is None:
                        reason = detect_data_tool_in_obj(obj, DATA_TOOLS)
                    if query_reason is None:
                        query_reason = detect_data_tool_in_obj(obj, QUERY_TOOLS)
        except OSError:
            pass

    return DetectionResult(
        has_call=bool(reason),
        has_query_call=bool(query_reason),
        user_turns=user_turns,
        match_reason=reason or "none",
        query_reason=query_reason or "none",
    )


def main() -> int:
    force_utf8_io()
    parser = argparse.ArgumentParser()
    parser.add_argument("transcript_path")
    parser.add_argument("project_dir")
    parser.add_argument("--marker-path", default=None)
    args = parser.parse_args()

    result = detect(args.transcript_path, args.project_dir, args.marker_path)
    print(f"HAS_CALL={1 if result.has_call else 0}")
    print(f"HAS_QUERY_CALL={1 if result.has_query_call else 0}")
    print(f"USER_TURNS={result.user_turns}")
    print(f"MATCH_REASON={result.match_reason}")
    print(f"QUERY_REASON={result.query_reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
