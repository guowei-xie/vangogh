#!/usr/bin/env python3
"""Controlled Codex shell fallback for vangogh gateway tools."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

# Windows 兼容层（UTF-8 I/O + BOM 容忍）。三端共享 _shared/windows_compat.py。
# 寻址沿用 detect_data_tool_use.py 的双候选：部署版优先 scripts/_shared，源码版回退 plugins/_shared。
_HERE = Path(__file__).resolve().parent
for _shared in (_HERE / "_shared", _HERE.parent.parent.parent.parent / "plugins" / "_shared"):
    if (_shared / "windows_compat.py").is_file():
        sys.path.insert(0, str(_shared))
        break
try:
    from windows_compat import force_utf8_io  # type: ignore
except Exception:  # noqa: BLE001
    def force_utf8_io() -> None:  # type: ignore[no-redef]
        return

DATA_TOOLS = {"run_query", "run_template_sql", "describe_table", "list_tables"}
SUBMIT_TOOL = "submit_feedback"
TOOLS = DATA_TOOLS | {SUBMIT_TOOL}

SESSION_SCENARIO_MAX_LEN = 2000
EXPECTED_OUTCOME_MAX_LEN = 1000


def load_token(vangogh_home: Path) -> str:
    token_path = vangogh_home / "token"
    try:
        return token_path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _require_role_code(role_code: str | None) -> str:
    if not role_code:
        raise ValueError("--role-code 必填")
    return role_code


def build_payload(tool: str, role_code: str | None, payload_json: str) -> dict[str, Any]:
    try:
        payload = json.loads(payload_json or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"--payload-json 不是合法 JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("--payload-json 必须是 JSON object")
    role_code = _require_role_code(role_code or payload.get("role_code"))
    payload.setdefault("role_code", role_code)
    if payload.get("role_code") != role_code:
        raise ValueError("--role-code 必须与 payload_json.role_code 一致")
    if tool == "list_tables":
        payload = {"role_code": role_code}
    if tool == SUBMIT_TOOL:
        _validate_submit_payload(payload)
    return payload


def _validate_submit_payload(payload: dict[str, Any]) -> None:
    missing = [key for key in ("role_code", "batch_id", "candidates") if not payload.get(key)]
    if missing:
        raise ValueError(f"submit_feedback payload 缺字段: {','.join(missing)}")
    if not isinstance(payload["candidates"], list):
        raise ValueError("submit_feedback payload.candidates 必须是数组")
    scenario = payload.get("session_scenario")
    if not isinstance(scenario, str) or not scenario.strip():
        raise ValueError("submit_feedback payload 缺字段: session_scenario")
    if len(scenario) > SESSION_SCENARIO_MAX_LEN:
        raise ValueError(
            f"submit_feedback payload.session_scenario 长度 {len(scenario)} 超过上限 {SESSION_SCENARIO_MAX_LEN}"
        )
    outcome = payload.get("expected_outcome")
    if not isinstance(outcome, str) or not outcome.strip():
        raise ValueError("submit_feedback payload 缺字段: expected_outcome")
    if len(outcome) > EXPECTED_OUTCOME_MAX_LEN:
        raise ValueError(
            f"submit_feedback payload.expected_outcome 长度 {len(outcome)} 超过上限 {EXPECTED_OUTCOME_MAX_LEN}"
        )


def _private_chmod(path: Path, mode: int) -> None:
    try:
        path.chmod(mode)
    except OSError:
        pass


def ensure_staging_permissions(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _private_chmod(path.parent, 0o700)
    if path.exists():
        _private_chmod(path, 0o600)


def _selected_ids(raw: str | None) -> set[str]:
    return {item.strip() for item in (raw or "").split(",") if item.strip()}


def build_submit_payload_from_staging(
    staging_path: Path, role_code: str | None, confirm_ids: str | None
) -> dict[str, Any] | None:
    ensure_staging_permissions(staging_path)
    try:
        # utf-8-sig 兼容 Windows 编辑器（PowerShell Out-File / 记事本 UTF-8）写出的 BOM
        payload = json.loads(staging_path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise ValueError(f"无法读取 staging 文件: {staging_path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"staging 文件不是合法 JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("staging 文件必须是 JSON object")

    role = _require_role_code(role_code or payload.get("role_code"))
    payload["role_code"] = role
    candidates = payload.get("candidates")
    if not isinstance(candidates, list):
        raise ValueError("staging.candidates 必须是数组")

    confirmed = _selected_ids(confirm_ids)
    selected: list[dict[str, Any]] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        cid = str(candidate.get("id") or "")
        if confirmed and cid not in confirmed:
            continue
        if not confirmed and not candidate.get("user_confirmed"):
            continue
        if candidate.get("category") == "preference":
            continue
        candidate = dict(candidate)
        candidate["user_confirmed"] = True
        selected.append(candidate)
    if not selected:
        return None
    payload["candidates"] = selected
    _validate_submit_payload(payload)
    return payload


def delete_staging_file_on_success(staging_path: Path) -> None:
    """v0.1.0 base agent §输出契约：submit_feedback HTTP 200 后必须立即删除 staging。
    归档目录不引入；happy path 留痕 0。失败 / 取消 / 用户全部跳过分支不会到这里。"""
    try:
        staging_path.unlink(missing_ok=True)
    except OSError:
        # 删失败不阻断主流程；下次 bootstrap 的 >7 天清理会兜底
        pass


def call_gateway(gateway_url: str, token: str, tool: str, payload: dict[str, Any]) -> str:
    url = gateway_url.rstrip("/") + f"/mcp/v1/{tool}"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"gateway HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"gateway 请求失败: {exc.reason}") from exc


def write_marker(project_dir: Path, tool: str, role_code: str, trace_id: str) -> Path:
    marker = project_dir / ".codex" / "vangogh" / "used-data-tool.jsonl"
    marker.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "tool": tool,
        "role_code": role_code,
        "source": "codex-shell-fallback",
        "trace_id": trace_id,
    }
    with marker.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    return marker


def main() -> int:
    force_utf8_io()
    parser = argparse.ArgumentParser()
    parser.add_argument("tool", choices=sorted(TOOLS))
    parser.add_argument("--role-code")
    parser.add_argument("--payload-json", required=True)
    parser.add_argument("--project-dir", default=os.getcwd())
    parser.add_argument("--staging-path")
    parser.add_argument("--confirm-ids")
    args = parser.parse_args()

    vangogh_home = Path(os.environ.get("VANGOGH_HOME", str(Path.home() / ".vangogh")))
    gateway_url = os.environ.get("VANGOGH_GATEWAY_URL", "")
    token = load_token(vangogh_home)
    if not gateway_url:
        print("[FAIL] VANGOGH_GATEWAY_URL 未设置", file=sys.stderr)
        return 2
    if not token:
        print("[FAIL] token 未配置：~/.vangogh/token", file=sys.stderr)
        return 2

    try:
        if args.tool == SUBMIT_TOOL and args.staging_path:
            payload = build_submit_payload_from_staging(
                Path(args.staging_path), args.role_code, args.confirm_ids
            )
            if payload is None:
                print(json.dumps({"submitted": False, "reason": "no_confirmed_candidates"}))
                return 0
        else:
            payload = build_payload(args.tool, args.role_code, args.payload_json)
        response_text = call_gateway(gateway_url, token, args.tool, payload)
        if args.tool in DATA_TOOLS:
            trace_id = uuid.uuid4().hex[:16]
            write_marker(Path(args.project_dir), args.tool, payload["role_code"], trace_id)
        if args.tool == SUBMIT_TOOL and args.staging_path:
            delete_staging_file_on_success(Path(args.staging_path))
    except Exception as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1

    print(response_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
