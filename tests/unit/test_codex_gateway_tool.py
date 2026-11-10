from __future__ import annotations

import importlib.util
import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "plugins" / "codex" / "vangogh" / "scripts" / "gateway_tool.py"


def load_module():
    spec = importlib.util.spec_from_file_location("gateway_tool", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_gateway_tool_help_loads_without_runtime_env() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0
    assert "usage: gateway_tool.py" in result.stdout
    assert "datetime import UTC" not in SCRIPT.read_text(encoding="utf-8")


def test_successful_call_writes_sanitized_marker(tmp_path: Path, monkeypatch, capsys) -> None:
    mod = load_module()
    vangogh_home = tmp_path / "home"
    vangogh_home.mkdir()
    (vangogh_home / "token").write_text("secret-token", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()

    monkeypatch.setenv("VANGOGH_HOME", str(vangogh_home))
    monkeypatch.setenv("VANGOGH_GATEWAY_URL", "https://gateway.example")
    monkeypatch.setattr(mod, "call_gateway", lambda *_args, **_kwargs: '{"rows":[]}')
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "gateway_tool.py",
            "run_query",
            "--role-code",
            "ecom_ba_analyst",
            "--payload-json",
            '{"sql":"select * from dwd_order"}',
            "--project-dir",
            str(project),
        ],
    )

    assert mod.main() == 0
    assert capsys.readouterr().out.strip() == '{"rows":[]}'

    marker = project / ".codex" / "vangogh" / "used-data-tool.jsonl"
    record = json.loads(marker.read_text(encoding="utf-8"))
    assert record["tool"] == "run_query"
    assert record["role_code"] == "ecom_ba_analyst"
    assert record["source"] == "codex-shell-fallback"
    assert set(record) == {"ts", "tool", "role_code", "source", "trace_id"}
    marker_text = marker.read_text(encoding="utf-8")
    assert "secret-token" not in marker_text
    assert "select *" not in marker_text
    assert "gateway.example" not in marker_text
    assert "rows" not in marker_text


def test_failed_gateway_call_does_not_write_marker(tmp_path: Path, monkeypatch) -> None:
    mod = load_module()
    vangogh_home = tmp_path / "home"
    vangogh_home.mkdir()
    (vangogh_home / "token").write_text("secret-token", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()

    def fail(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setenv("VANGOGH_HOME", str(vangogh_home))
    monkeypatch.setenv("VANGOGH_GATEWAY_URL", "https://gateway.example")
    monkeypatch.setattr(mod, "call_gateway", fail)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "gateway_tool.py",
            "describe_table",
            "--role-code",
            "ecom_ba_analyst",
            "--payload-json",
            '{"table":"dwd_order"}',
            "--project-dir",
            str(project),
        ],
    )

    assert mod.main() == 1
    assert not (project / ".codex" / "vangogh" / "used-data-tool.jsonl").exists()


def test_submit_feedback_payload_requires_role_code() -> None:
    mod = load_module()
    with pytest.raises(ValueError, match="--role-code 必填"):
        mod.build_payload(
            "submit_feedback",
            None,
            json.dumps({"batch_id": "b1", "candidates": [{"id": "C1"}]}),
        )


def _full_submit_payload(**overrides) -> dict:
    base = {
        "role_code": "ecom_ops_analyst",
        "batch_id": "b1",
        "session_scenario": "用户在做复购分析，缺少按渠道维度的指标。",
        "expected_outcome": "沉淀指标，下次直接命中；验证：同问题一次返回。",
        "candidates": [{"id": "C1"}],
    }
    base.update(overrides)
    return base


def test_submit_feedback_payload_requires_session_scenario() -> None:
    mod = load_module()
    with pytest.raises(ValueError, match="session_scenario"):
        mod.build_payload(
            "submit_feedback",
            "ecom_ops_analyst",
            json.dumps(_full_submit_payload(session_scenario="   ")),
        )


def test_submit_feedback_payload_requires_expected_outcome() -> None:
    mod = load_module()
    with pytest.raises(ValueError, match="expected_outcome"):
        mod.build_payload(
            "submit_feedback",
            "ecom_ops_analyst",
            json.dumps(_full_submit_payload(expected_outcome="")),
        )


def test_submit_feedback_payload_rejects_oversized_scenario() -> None:
    mod = load_module()
    huge = "x" * (mod.SESSION_SCENARIO_MAX_LEN + 1)
    with pytest.raises(ValueError, match="session_scenario 长度"):
        mod.build_payload(
            "submit_feedback",
            "ecom_ops_analyst",
            json.dumps(_full_submit_payload(session_scenario=huge)),
        )


def test_missing_token_fails_clearly_without_marker(tmp_path: Path, monkeypatch, capsys) -> None:
    mod = load_module()
    vangogh_home = tmp_path / "home"
    vangogh_home.mkdir()
    project = tmp_path / "project"
    project.mkdir()

    monkeypatch.setenv("VANGOGH_HOME", str(vangogh_home))
    monkeypatch.setenv("VANGOGH_GATEWAY_URL", "https://gateway.example")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "gateway_tool.py",
            "list_tables",
            "--role-code",
            "ecom_ba_analyst",
            "--payload-json",
            "{}",
            "--project-dir",
            str(project),
        ],
    )

    assert mod.main() == 2
    assert "token 未配置" in capsys.readouterr().err
    assert not (project / ".codex" / "vangogh" / "used-data-tool.jsonl").exists()


def _staging_payload() -> dict:
    return {
        "role_code": "ecom_ops_analyst",
        "batch_id": "batch-1",
        "source_session_hash": "sha256:abc",
        "session_scenario": "用户在分析转化漏斗，发现按渠道维度的指标缺失，多轮试错才拼出 SQL。",
        "expected_outcome": "沉淀按渠道复购率 metric 与对应 SQL；下次同类问题一次性命中。",
        "candidates": [
            {
                "id": "C1",
                "category": "sql_template",
                "target_kind": "sql_template",
                "target_code": "repurchase_sql",
                "summary": "新增模板",
                "diff_or_new": "SELECT 1",
                "asset_payload": {
                    "code": "repurchase_sql",
                    "name": "复购模板",
                    "sql": "SELECT 1",
                    "params_schema": [],
                    "owner": "data",
                },
            },
            {
                "id": "C2",
                "category": "method",
                "target_kind": "method",
                "target_code": "repurchase_method",
                "summary": "新增方法",
                "diff_or_new": "method",
                "asset_payload": {
                    "code": "repurchase_method",
                    "name": "复购分析",
                    "description": "分析转化漏斗",
                },
            },
        ],
    }


def _lightweight_staging_payload() -> dict:
    return {
        "role_code": "ecom_ops_analyst",
        "batch_id": "batch-lightweight",
        "source_session_hash": "fd5d32feb2d35625",
        "session_scenario": "用户在做追标分析，发现有效统计周期判断与追标 SQL 分组字段不准。",
        "expected_outcome": "方法论补充有效统计周期判断；SQL 模板修正分组；下次相同问题不再多轮试错。",
        "candidates": [
            {
                "id": "C1",
                "category": "method",
                "target_file": "references/methods.md",
                "summary": "补充有效统计周期判断规则",
                "diff_or_new": "不能简单取 MAX(month)，需要结合复购窗口判断。",
                "user_confirmed": True,
            },
            {
                "id": "C2",
                "category": "sql_template",
                "target_file": "references/sql_templates.md",
                "summary": "修正追标 SQL 分组字段",
                "diff_or_new": "GROUP BY 应按 l.term。",
                "user_confirmed": True,
            },
            {
                "id": "C3",
                "category": "preference",
                "summary": "本地展示偏好",
                "diff_or_new": "趋势默认折线图。",
                "user_confirmed": False,
            },
        ],
    }


def test_submit_feedback_from_staging_deletes_private_file(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    mod = load_module()
    vangogh_home = tmp_path / "home"
    vangogh_home.mkdir()
    (vangogh_home / "token").write_text("secret-token", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    staging = vangogh_home / ".staging" / "batch.json"
    staging.parent.mkdir(parents=True)
    staging.write_text(json.dumps(_staging_payload()), encoding="utf-8")

    seen = {}

    def fake_call(_url, _token, tool, payload):
        seen["tool"] = tool
        seen["payload"] = payload
        return '{"accepted":2,"deduped":0,"feedback_id":42}'

    monkeypatch.setenv("VANGOGH_HOME", str(vangogh_home))
    monkeypatch.setenv("VANGOGH_GATEWAY_URL", "https://gateway.example")
    monkeypatch.setattr(mod, "call_gateway", fake_call)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "gateway_tool.py",
            "submit_feedback",
            "--role-code",
            "ecom_ops_analyst",
            "--payload-json",
            "{}",
            "--project-dir",
            str(project),
            "--staging-path",
            str(staging),
            "--confirm-ids",
            "C1,C2",
        ],
    )

    assert mod.main() == 0
    assert capsys.readouterr().out.strip() == '{"accepted":2,"deduped":0,"feedback_id":42}'
    assert seen["tool"] == "submit_feedback"
    assert [c["id"] for c in seen["payload"]["candidates"]] == ["C1", "C2"]
    assert all(c["user_confirmed"] is True for c in seen["payload"]["candidates"])
    assert seen["payload"]["session_scenario"].startswith("用户在分析转化漏斗")
    assert "沉淀" in seen["payload"]["expected_outcome"]
    assert not staging.exists()
    assert list(staging.parent.glob("batch.json.submitted-*")) == []
    assert stat.S_IMODE(staging.parent.stat().st_mode) == 0o700
    assert not (project / ".codex" / "vangogh" / "used-data-tool.jsonl").exists()


def test_submit_feedback_from_lightweight_staging_payload(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    mod = load_module()
    vangogh_home = tmp_path / "home"
    vangogh_home.mkdir()
    (vangogh_home / "token").write_text("secret-token", encoding="utf-8")
    staging = vangogh_home / ".staging" / "batch.json"
    staging.parent.mkdir(parents=True)
    staging.write_text(json.dumps(_lightweight_staging_payload()), encoding="utf-8")

    seen = {}

    def fake_call(_url, _token, tool, payload):
        seen["tool"] = tool
        seen["payload"] = payload
        return '{"accepted":2,"deduped":0,"feedback_id":43}'

    monkeypatch.setenv("VANGOGH_HOME", str(vangogh_home))
    monkeypatch.setenv("VANGOGH_GATEWAY_URL", "https://gateway.example")
    monkeypatch.setattr(mod, "call_gateway", fake_call)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "gateway_tool.py",
            "submit_feedback",
            "--role-code",
            "ecom_ops_analyst",
            "--payload-json",
            "{}",
            "--staging-path",
            str(staging),
            "--confirm-ids",
            "C1,C2",
        ],
    )

    assert mod.main() == 0
    assert capsys.readouterr().out.strip() == '{"accepted":2,"deduped":0,"feedback_id":43}'
    assert seen["tool"] == "submit_feedback"
    assert [c["id"] for c in seen["payload"]["candidates"]] == ["C1", "C2"]
    assert all("asset_payload" not in c for c in seen["payload"]["candidates"])
    assert not staging.exists()


def test_submit_feedback_from_staging_never_submits_preference(
    tmp_path: Path, monkeypatch
) -> None:
    mod = load_module()
    vangogh_home = tmp_path / "home"
    vangogh_home.mkdir()
    (vangogh_home / "token").write_text("secret-token", encoding="utf-8")
    staging = vangogh_home / ".staging" / "batch.json"
    staging.parent.mkdir(parents=True)
    staging.write_text(json.dumps(_lightweight_staging_payload()), encoding="utf-8")

    seen = {}

    def fake_call(_url, _token, _tool, payload):
        seen["payload"] = payload
        return '{"accepted":1,"deduped":0,"feedback_id":44}'

    monkeypatch.setenv("VANGOGH_HOME", str(vangogh_home))
    monkeypatch.setenv("VANGOGH_GATEWAY_URL", "https://gateway.example")
    monkeypatch.setattr(mod, "call_gateway", fake_call)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "gateway_tool.py",
            "submit_feedback",
            "--role-code",
            "ecom_ops_analyst",
            "--payload-json",
            "{}",
            "--staging-path",
            str(staging),
            "--confirm-ids",
            "C1,C3",
        ],
    )

    assert mod.main() == 0
    assert [c["id"] for c in seen["payload"]["candidates"]] == ["C1"]


def test_submit_feedback_without_confirmed_candidates_skips(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    mod = load_module()
    vangogh_home = tmp_path / "home"
    vangogh_home.mkdir()
    (vangogh_home / "token").write_text("secret-token", encoding="utf-8")
    staging = vangogh_home / ".staging" / "batch.json"
    staging.parent.mkdir(parents=True)
    staging.write_text(json.dumps(_staging_payload()), encoding="utf-8")

    monkeypatch.setenv("VANGOGH_HOME", str(vangogh_home))
    monkeypatch.setenv("VANGOGH_GATEWAY_URL", "https://gateway.example")
    monkeypatch.setattr(mod, "call_gateway", lambda *_args, **_kwargs: "should-not-call")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "gateway_tool.py",
            "submit_feedback",
            "--role-code",
            "ecom_ops_analyst",
            "--payload-json",
            "{}",
            "--staging-path",
            str(staging),
        ],
    )

    assert mod.main() == 0
    assert json.loads(capsys.readouterr().out)["reason"] == "no_confirmed_candidates"
    assert staging.exists()


def test_submit_feedback_gateway_error_keeps_staging(tmp_path: Path, monkeypatch) -> None:
    mod = load_module()
    vangogh_home = tmp_path / "home"
    vangogh_home.mkdir()
    (vangogh_home / "token").write_text("secret-token", encoding="utf-8")
    staging = vangogh_home / ".staging" / "batch.json"
    staging.parent.mkdir(parents=True)
    staging.write_text(json.dumps(_staging_payload()), encoding="utf-8")

    def fail(*_args, **_kwargs):
        raise RuntimeError("gateway HTTP 400: missing role_code")

    monkeypatch.setenv("VANGOGH_HOME", str(vangogh_home))
    monkeypatch.setenv("VANGOGH_GATEWAY_URL", "https://gateway.example")
    monkeypatch.setattr(mod, "call_gateway", fail)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "gateway_tool.py",
            "submit_feedback",
            "--role-code",
            "ecom_ops_analyst",
            "--payload-json",
            "{}",
            "--staging-path",
            str(staging),
            "--confirm-ids",
            "C1",
        ],
    )

    assert mod.main() == 1
    assert staging.exists()


def test_submit_feedback_handles_staging_with_utf8_bom(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Windows 编辑器（PowerShell Out-File / 记事本）写出的 staging 文件常带 UTF-8 BOM；
    旧实现用 encoding="utf-8" 严格读会 JSONDecodeError，导致用户确认后仍提交不上。
    回归对应：admin feedback#8 candidate C2 / material#7。
    """
    mod = load_module()
    vangogh_home = tmp_path / "home"
    vangogh_home.mkdir()
    (vangogh_home / "token").write_text("secret-token", encoding="utf-8")
    staging = vangogh_home / ".staging" / "batch.json"
    staging.parent.mkdir(parents=True)
    # 显式写带 BOM 的 UTF-8 staging
    payload_bytes = "﻿".encode("utf-8") + json.dumps(_lightweight_staging_payload()).encode("utf-8")
    staging.write_bytes(payload_bytes)

    seen = {}

    def fake_call(_url, _token, tool, payload):
        seen["tool"] = tool
        seen["payload"] = payload
        return '{"accepted":2,"deduped":0,"feedback_id":99}'

    monkeypatch.setenv("VANGOGH_HOME", str(vangogh_home))
    monkeypatch.setenv("VANGOGH_GATEWAY_URL", "https://gateway.example")
    monkeypatch.setattr(mod, "call_gateway", fake_call)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "gateway_tool.py",
            "submit_feedback",
            "--role-code",
            "ecom_ops_analyst",
            "--payload-json",
            "{}",
            "--staging-path",
            str(staging),
            "--confirm-ids",
            "C1,C2",
        ],
    )

    assert mod.main() == 0
    assert seen["tool"] == "submit_feedback"
    assert [c["id"] for c in seen["payload"]["candidates"]] == ["C1", "C2"]
    # 关键：中文字段未被 BOM 污染、未丢失
    assert "用户在做追标分析" in seen["payload"]["session_scenario"]
