"""data-collector 的本机脚本：暂存（脱敏 + 批次号 + 权限）与追加本地偏好。

0.1.15 回归里 /collect 的每一步（调 mask_diff、mkdir、写文件）都要单独授权，暂存文件的权限和
批次号只能靠模型自觉。现在收进 collect_stage.py，这里断言它的契约。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "plugins" / "claude-code" / "vangogh" / "scripts"
STAGE = SCRIPTS / "collect_stage.py"
APPEND = SCRIPTS / "append_pref.py"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX 权限位")

BATCH = {
    "session_scenario": "分析复购，联系人 13800001234",
    "expected_outcome": "沉淀模板",
    "candidates": [
        {"category": "sql_template", "summary": "按渠道复购率 a@b.com", "diff_or_new": "订单 ORD12345678",
         "user_confirmed": True},
        {"category": "preference", "summary": "默认按渠道维度"},
        {"category": "metric", "summary": "口径修正", "diff_or_new": "无敏感信息"},
    ],
}


def _run(home: Path, *args: str, stdin: str = "") -> subprocess.CompletedProcess:
    env = {**os.environ, "VANGOGH_HOME": str(home), "HOME": str(home.parent)}
    return subprocess.run([sys.executable, str(STAGE), *args], input=stdin, capture_output=True, text=True,
                          env=env, check=False)


def _write(home: Path) -> tuple[str, Path]:
    res = _run(home, "write", "--role", "ecom-eda-bot", stdin=json.dumps(BATCH, ensure_ascii=False))
    assert res.returncode == 0, res.stderr
    batch_id = re.search(r"^batch_id: (.+)$", res.stdout, re.M).group(1)
    return batch_id, Path(re.search(r"^staging: (.+)$", res.stdout, re.M).group(1))


def test_write_masks_generates_batch_id_and_locks_down_permissions(tmp_path: Path) -> None:
    home = tmp_path / "vangogh"
    batch_id, path = _write(home)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:]+[+-][\d:]+:ecom-eda-bot:[a-z0-9]{6}", batch_id) and len(batch_id) <= 64
    assert path.parent == home / ".staging" and ":" not in path.name
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert path.stat().st_mode & 0o777 == 0o600
    text = path.read_text(encoding="utf-8")
    for secret in ("13800001234", "a@b.com", "ORD12345678"):
        assert secret not in text
    data = json.loads(text)
    assert data["role_code"] == "ecom-eda-bot" and data["batch_id"] == batch_id
    assert re.fullmatch(r"[0-9a-f]{16}", data["source_session_hash"])
    assert [c["id"] for c in data["candidates"]] == ["C1", "C2", "C3"]
    # 模型自己写的 user_confirmed 不算数：确认只能走 confirm
    assert not any(c["user_confirmed"] for c in data["candidates"])


def test_batch_ids_differ_between_runs(tmp_path: Path) -> None:
    assert _write(tmp_path / "vangogh")[0] != _write(tmp_path / "vangogh")[0]


def test_confirm_outputs_submit_payload_without_local_only_items(tmp_path: Path) -> None:
    home = tmp_path / "vangogh"
    batch_id, path = _write(home)
    res = _run(home, "confirm", "--batch-id", batch_id, "--pick", "all")
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    assert set(payload) == {"role_code", "batch_id", "source_session_hash", "session_scenario",
                            "expected_outcome", "candidates"}
    assert [c["id"] for c in payload["candidates"]] == ["C1", "C3"], "preference 不进 submit_feedback"
    assert all(c["user_confirmed"] for c in payload["candidates"])

    picked = json.loads(_run(home, "confirm", "--batch-id", batch_id, "--pick", "3").stdout)
    assert [c["id"] for c in picked["candidates"]] == ["C3"]
    assert path.stat().st_mode & 0o777 == 0o600

    assert _run(home, "remove", "--batch-id", batch_id).returncode == 0 and not path.exists()
    assert _run(home, "confirm", "--batch-id", batch_id, "--pick", "all").returncode == 1


@pytest.mark.parametrize("args,stdin", [
    (["write", "--role", "../evil"], json.dumps(BATCH)),
    (["write", "--role", "r1"], "not json"),
    (["write", "--role", "r1"], json.dumps({"candidates": []})),
    (["write", "--role", "r1", "--batch-id", "../../x"], json.dumps(BATCH)),
    (["remove", "--batch-id", "../../etc/passwd"], ""),
])
def test_bad_input_is_rejected_without_writing(tmp_path: Path, args: list[str], stdin: str) -> None:
    home = tmp_path / "vangogh"
    assert _run(home, *args, stdin=stdin).returncode == 2
    assert not list(home.rglob("*.json"))


def test_append_pref_creates_private_file_and_does_not_half_write(tmp_path: Path) -> None:
    home = tmp_path / "vangogh"
    env = {**os.environ, "VANGOGH_HOME": str(home), "HOME": str(tmp_path), "VANGOGH_GATEWAY_URL": "http://127.0.0.1:9"}
    old = os.umask(0o022)
    try:
        res = subprocess.run([sys.executable, str(APPEND), "常用维度"], input="默认按渠道", capture_output=True,
                             text=True, env=env, check=False)
    finally:
        os.umask(old)
    assert res.returncode == 0, res.stderr
    pref = home / "preferences.md"
    assert pref.stat().st_mode & 0o777 == 0o600
    assert "## 常用维度\n默认按渠道" in pref.read_text(encoding="utf-8")

    # 超出上限：拒绝，且不能把默认模板先写进一个空文件
    home2 = tmp_path / "vangogh2"
    res = subprocess.run([sys.executable, str(APPEND), "长"], input="字" * 5000, capture_output=True, text=True,
                         env={**env, "VANGOGH_HOME": str(home2)}, check=False)
    assert res.returncode == 3
    assert (home2 / "preferences.md").read_text(encoding="utf-8") == ""


def test_write_reads_draft_file_and_deletes_it(tmp_path: Path) -> None:
    """带 JSON 的 heredoc 会被 Claude Code 当成展开混淆拦下，所以模型先落草稿、脚本读文件。"""
    home = tmp_path / "vangogh"
    staging = home / ".staging"
    staging.mkdir(parents=True)
    draft = staging / "draft-ab12cd.json"
    draft.write_text(json.dumps(BATCH, ensure_ascii=False), encoding="utf-8")
    res = _run(home, "write", "--role", "ecom-eda-bot", "--input", str(draft))
    assert res.returncode == 0, res.stderr
    assert not draft.exists(), "草稿是未脱敏原文，读完必须删"
    path = Path(re.search(r"^staging: (.+)$", res.stdout, re.M).group(1))
    assert path.stat().st_mode & 0o777 == 0o600 and "13800001234" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["../outside.json", "notes.json", "draft-x.txt"])
def test_write_rejects_draft_outside_staging(tmp_path: Path, name: str) -> None:
    home = tmp_path / "vangogh"
    (home / ".staging").mkdir(parents=True)
    target = (home / ".staging" / name).resolve()
    target.write_text(json.dumps(BATCH), encoding="utf-8")
    res = _run(home, "write", "--role", "ecom-eda-bot", "--input", str(target))
    assert res.returncode == 2 and "draft-" in res.stderr
    assert target.exists(), "不认的文件不能动"


def test_append_pref_reads_body_from_staging_draft(tmp_path: Path) -> None:
    home = tmp_path / "vangogh"
    (home / ".staging").mkdir(parents=True)
    draft = home / ".staging" / "draft-pref01.txt"
    draft.write_text('筛选写成 {"is_tmp_class": 0}', encoding="utf-8")
    env = {**os.environ, "VANGOGH_HOME": str(home), "HOME": str(tmp_path), "VANGOGH_GATEWAY_URL": "http://127.0.0.1:9"}
    res = subprocess.run([sys.executable, str(APPEND), "默认口径", "--file", str(draft)], capture_output=True,
                         text=True, env=env, check=False)
    assert res.returncode == 0, res.stderr
    assert '{"is_tmp_class": 0}' in (home / "preferences.md").read_text(encoding="utf-8") and not draft.exists()
    bad = subprocess.run([sys.executable, str(APPEND), "默认口径", "--file", str(home / "token")],
                         capture_output=True, text=True, env=env, check=False)
    assert bad.returncode == 2


def test_list_shows_pending_batches_and_long_role_gets_clear_error(tmp_path: Path) -> None:
    home = tmp_path / "vangogh"
    assert "没有待处理的批次" in _run(home, "list").stdout
    batch_id, _ = _write(home)
    out = _run(home, "list").stdout
    assert batch_id in out and "C1 | sql_template" in out
    # 带点号的角色编码与 bootstrap 同规则，能暂存
    dotted = _run(home, "write", "--role", "team.v2", stdin=json.dumps(BATCH, ensure_ascii=False))
    assert dotted.returncode == 0, dotted.stderr
    long_role = _run(home, "write", "--role", "r" * 40, stdin=json.dumps(BATCH, ensure_ascii=False))
    assert long_role.returncode == 2 and "角色编码太长" in long_role.stderr
