"""plugins/_shared/self_update.py + 运营 skill 的 self_update.py。

这条链路一旦出错就是「用户的插件被换坏了」，所以测试重心全在**失败面**：
校验不过、归档不完整、开关关闭时，必须一个字节都不动现有安装。
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import tarfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_UPDATER = REPO_ROOT / "plugins" / "_shared" / "self_update.py"
SKILL_UPDATER = REPO_ROOT / "skills" / "vangogh-operate" / "scripts" / "self_update.py"

PLUGIN_FILES = {
    ".claude-plugin/marketplace.json": '{"name":"vangogh-internal"}',
    ".mcp.json": '{"mcpServers":{}}',
    "defaults/preferences.md": "# prefs\n",
    "scripts/render_mcp_config.py": "print('noop')\n",
    "scripts/bootstrap.sh": "#!/usr/bin/env bash\n",
}


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def updater():
    return _load(PLUGIN_UPDATER, "vangogh_self_update")


@pytest.fixture()
def skill_updater():
    return _load(SKILL_UPDATER, "operate_self_update")


def _make_tar(files: dict[str, str], top: str = "vangogh") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as archive:
        for rel, content in files.items():
            data = content.encode("utf-8")
            info = tarfile.TarInfo(f"{top}/{rel}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _plugin_payload(version: str, *, drop: str = "") -> bytes:
    files = {"plugin.json": json.dumps({"name": "vangogh", "version": version}), **PLUGIN_FILES}
    files.pop(drop, None)
    return _make_tar(files)


def _install_plugin(root: Path, version: str) -> Path:
    plugin_dir = root / "plugin"
    for rel, content in {
        "plugin.json": json.dumps({"name": "vangogh", "version": version}),
        **PLUGIN_FILES,
    }.items():
        target = plugin_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return plugin_dir


def _fake_http(mod, *, meta: dict | None, tar: bytes | None):
    """按 URL 分发假响应；meta=None 模拟网关不可达。"""

    def _get(url: str, timeout: int):  # noqa: ARG001
        if url.endswith("plugin-version.json"):
            return json.dumps(meta).encode("utf-8") if meta is not None else None
        if url.endswith(".tar.gz"):
            return tar
        return None

    mod.http_get = _get


def _run(mod, args: list[str], home: Path, plugin_dir: Path) -> int:
    return mod.main([*args, "--vangogh-home", str(home), "--plugin-dir", str(plugin_dir),
                     "--gateway-url", "http://gw.test"])


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "vangogh"
    (home / "cache").mkdir(parents=True)
    monkeypatch.setenv("VANGOGH_HOME", str(home))
    monkeypatch.delenv("VANGOGH_AUTO_UPDATE", raising=False)
    return home


def test_same_version_downloads_nothing(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _fake_http(updater, meta={"version": "0.1.10"}, tar=b"should-not-be-used")

    assert _run(updater, ["--prepare"], env, plugin_dir) == 0
    assert not (env / ".staging" / "claude.ready.json").exists()
    assert not list((env / ".staging").glob("claude-*"))


def test_checksum_mismatch_aborts(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _fake_http(updater, meta={"version": "0.1.11", "sha256": "deadbeef"}, tar=_plugin_payload("0.1.11"))

    assert _run(updater, ["--prepare"], env, plugin_dir) == 0
    assert not (env / ".staging" / "claude.ready.json").exists()
    assert json.loads((plugin_dir / "plugin.json").read_text())["version"] == "0.1.10"


def test_incomplete_archive_aborts(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    tar = _plugin_payload("0.1.11", drop=".mcp.json")
    _fake_http(updater, meta={"version": "0.1.11", "sha256": hashlib.sha256(tar).hexdigest()}, tar=tar)

    assert _run(updater, ["--prepare"], env, plugin_dir) == 0
    assert not (env / ".staging" / "claude.ready.json").exists()
    assert json.loads((plugin_dir / "plugin.json").read_text())["version"] == "0.1.10"


def test_prepare_then_apply_swaps_directory(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    tar = _plugin_payload("0.1.11")
    _fake_http(updater, meta={"version": "0.1.11", "sha256": hashlib.sha256(tar).hexdigest()}, tar=tar)

    assert _run(updater, ["--prepare"], env, plugin_dir) == 0
    ready = json.loads((env / ".staging" / "claude.ready.json").read_text())
    assert ready["version"] == "0.1.11"
    # prepare 只准备，不动现役目录
    assert json.loads((plugin_dir / "plugin.json").read_text())["version"] == "0.1.10"

    assert _run(updater, ["--apply-if-ready"], env, plugin_dir) == 0
    assert json.loads((plugin_dir / "plugin.json").read_text())["version"] == "0.1.11"
    assert (plugin_dir.parent / "plugin.prev").is_dir()
    assert not (env / ".staging" / "claude.ready.json").exists()
    notice = (env / "cache" / "update-notice.txt").read_text(encoding="utf-8")
    assert "0.1.10 → 0.1.11" in notice


def test_apply_rejects_broken_staging(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    tar = _plugin_payload("0.1.11")
    _fake_http(updater, meta={"version": "0.1.11", "sha256": hashlib.sha256(tar).hexdigest()}, tar=tar)
    assert _run(updater, ["--prepare"], env, plugin_dir) == 0

    staging = Path(json.loads((env / ".staging" / "claude.ready.json").read_text())["path"])
    (staging / ".mcp.json").unlink()

    assert _run(updater, ["--apply-if-ready"], env, plugin_dir) == 0
    assert json.loads((plugin_dir / "plugin.json").read_text())["version"] == "0.1.10"
    assert not staging.exists()


def test_auto_update_switch_off(updater, env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    tar = _plugin_payload("0.1.11")
    _fake_http(updater, meta={"version": "0.1.11", "sha256": hashlib.sha256(tar).hexdigest()}, tar=tar)
    monkeypatch.setenv("VANGOGH_AUTO_UPDATE", "0")

    assert _run(updater, ["--prepare"], env, plugin_dir) == 0
    assert not (env / ".staging" / "claude.ready.json").exists()

    # 手动路径不受开关限制
    assert _run(updater, ["--now"], env, plugin_dir) == 0
    assert json.loads((plugin_dir / "plugin.json").read_text())["version"] == "0.1.11"


def test_check_is_read_only(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    tar = _plugin_payload("0.1.11")
    _fake_http(updater, meta={"version": "0.1.11", "sha256": hashlib.sha256(tar).hexdigest()}, tar=tar)

    assert _run(updater, ["--check"], env, plugin_dir) == 0
    assert json.loads((plugin_dir / "plugin.json").read_text())["version"] == "0.1.10"
    assert not (env / ".staging" / "claude.ready.json").exists()


def test_rollback_restores_previous(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    tar = _plugin_payload("0.1.11")
    _fake_http(updater, meta={"version": "0.1.11", "sha256": hashlib.sha256(tar).hexdigest()}, tar=tar)
    assert _run(updater, ["--now"], env, plugin_dir) == 0
    assert json.loads((plugin_dir / "plugin.json").read_text())["version"] == "0.1.11"

    assert _run(updater, ["--rollback"], env, plugin_dir) == 0
    assert json.loads((plugin_dir / "plugin.json").read_text())["version"] == "0.1.10"


def test_gateway_unreachable_is_noop(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _fake_http(updater, meta=None, tar=None)

    assert _run(updater, ["--prepare"], env, plugin_dir) == 0
    assert json.loads((plugin_dir / "plugin.json").read_text())["version"] == "0.1.10"
    assert not (env / ".staging" / "claude.ready.json").exists()


# --- 运营 skill ---------------------------------------------------------------

SKILL_FILES = {
    "SKILL.md": "---\nname: vangogh-operate\n---\n",
    "scripts/vangogh_admin.py": "print('admin')\n",
    "assets/config.example.yaml": "admin:\n  base_url: x\n",
}


def _install_skill(root: Path, version: str) -> Path:
    skill_dir = root / "skills" / "vangogh-operate"
    for rel, content in {"VERSION": f"{version}\n", **SKILL_FILES}.items():
        target = skill_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return skill_dir


def test_skill_apply_preserves_config(skill_updater, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    skill_dir = _install_skill(tmp_path / "dot-claude", "0.1.8")
    config = skill_dir / "config.yaml"
    config.write_text("admin:\n  token: SECRET\n", encoding="utf-8")
    os.chmod(config, 0o600)

    tar = _make_tar({"VERSION": "0.1.9\n", **SKILL_FILES}, top="vangogh-operate")
    monkeypatch.setattr(skill_updater, "SKILL_DIR", skill_dir)
    _fake_http(skill_updater, meta={"version": "0.1.9", "sha256": hashlib.sha256(tar).hexdigest()}, tar=tar)

    assert skill_updater.main(["--apply", "--gateway-url", "http://gw.test"]) == 0
    assert (skill_dir / "VERSION").read_text().strip() == "0.1.9"
    assert config.read_text(encoding="utf-8") == "admin:\n  token: SECRET\n"
    assert oct(config.stat().st_mode)[-3:] == "600"
    # 备份不能留在 skills/ 里，否则会被当成一个重名技能扫描到
    assert not list(skill_dir.parent.glob("*.prev"))


def test_skill_checksum_mismatch_keeps_old(skill_updater, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    skill_dir = _install_skill(tmp_path / "dot-claude", "0.1.8")
    tar = _make_tar({"VERSION": "0.1.9\n", **SKILL_FILES}, top="vangogh-operate")
    monkeypatch.setattr(skill_updater, "SKILL_DIR", skill_dir)
    _fake_http(skill_updater, meta={"version": "0.1.9", "sha256": "deadbeef"}, tar=tar)

    assert skill_updater.main(["--apply", "--gateway-url", "http://gw.test"]) == 1
    assert (skill_dir / "VERSION").read_text().strip() == "0.1.8"


def test_skill_check_is_read_only(skill_updater, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    skill_dir = _install_skill(tmp_path / "dot-claude", "0.1.8")
    monkeypatch.setattr(skill_updater, "SKILL_DIR", skill_dir)
    _fake_http(skill_updater, meta={"version": "0.1.9"}, tar=None)

    assert skill_updater.main(["--check", "--gateway-url", "http://gw.test"]) == 0
    assert (skill_dir / "VERSION").read_text().strip() == "0.1.8"
