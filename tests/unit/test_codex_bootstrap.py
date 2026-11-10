from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path


def test_bootstrap_prunes_role_cache_missing_from_remote(tmp_path: Path):
    vangogh_home = tmp_path / "home"
    cache = vangogh_home / "cache"
    cache.mkdir(parents=True)
    (vangogh_home / "token").write_text("token", encoding="utf-8")
    (cache / "RP-OLD.json").write_text(
        json.dumps({"role": "RP-OLD", "version": "v1"}),
        encoding="utf-8",
    )
    (cache / "RP-OPS.json").write_text(
        json.dumps({"role": "RP-OPS", "version": "v1"}),
        encoding="utf-8",
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text(
        """#!/usr/bin/env bash
args="$*"
if [[ "$args" == *"/mcp/v1/list_role_packs"* ]]; then
  printf '[{"code":"RP-OPS","current_version":"v2"}]'
elif [[ "$args" == *"/mcp/v1/get_role_pack"* ]]; then
  printf '{"role":"RP-OPS","version":"v2","checksum":"sha256:new"}'
else
  exit 1
fi
""",
        encoding="utf-8",
    )
    curl.chmod(0o755)

    env = {
        **os.environ,
        "VANGOGH_HOME": str(vangogh_home),
        "VANGOGH_GATEWAY_URL": "http://gateway.test",
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
    }
    script = Path("plugins/codex/vangogh/scripts/bootstrap.sh")

    proc = subprocess.run(
        ["bash", str(script)],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    assert not (cache / "RP-OLD.json").exists()
    assert json.loads((cache / "RP-OPS.json").read_text(encoding="utf-8"))["version"] == "v2"
    assert "清理过期 RP-OLD" in proc.stderr


def test_bootstrap_clears_role_cache_when_remote_returns_no_roles(tmp_path: Path):
    vangogh_home = tmp_path / "home"
    cache = vangogh_home / "cache"
    cache.mkdir(parents=True)
    (vangogh_home / "token").write_text("token", encoding="utf-8")
    (cache / "RP-OLD.json").write_text(
        json.dumps({"role": "RP-OLD", "version": "v1"}),
        encoding="utf-8",
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text(
        """#!/usr/bin/env bash
args="$*"
if [[ "$args" == *"/mcp/v1/list_role_packs"* ]]; then
  printf '[]'
else
  exit 1
fi
""",
        encoding="utf-8",
    )
    curl.chmod(0o755)

    env = {
        **os.environ,
        "VANGOGH_HOME": str(vangogh_home),
        "VANGOGH_GATEWAY_URL": "http://gateway.test",
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
    }
    script = Path("plugins/codex/vangogh/scripts/bootstrap.sh")

    proc = subprocess.run(
        ["bash", str(script)],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    assert list(cache.glob("*.json")) == []
    assert "当前 token 无可用角色包，已清理本地角色缓存" in proc.stderr
