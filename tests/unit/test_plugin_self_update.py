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
    "scripts/mcp_headers.sh": "#!/usr/bin/env bash\n",
    "scripts/bootstrap.sh": "#!/usr/bin/env bash\n",
}
GATEWAY = "https://gw.test"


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


def _manifest(version: str) -> str:
    return json.dumps({"name": "vangogh", "version": version})


def _plugin_payload(version: str, *, drop: str = "") -> bytes:
    """发布包形态：官方位置 .claude-plugin/plugin.json + 构建生成的根目录兼容副本。"""
    files = {".claude-plugin/plugin.json": _manifest(version), "plugin.json": _manifest(version), **PLUGIN_FILES}
    files.pop(drop, None)
    return _make_tar(files)


def _install_plugin(root: Path, version: str, *, legacy: bool = False) -> Path:
    """legacy=True 模拟旧版安装：描述文件只在根目录。"""
    plugin_dir = root / "plugin"
    manifest_rel = "plugin.json" if legacy else ".claude-plugin/plugin.json"
    for rel, content in {manifest_rel: _manifest(version), **PLUGIN_FILES}.items():
        target = plugin_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return plugin_dir


def _ver(plugin_dir: Path) -> str:
    for rel in (".claude-plugin/plugin.json", "plugin.json"):
        if (plugin_dir / rel).is_file():
            return json.loads((plugin_dir / rel).read_text())["version"]
    return ""


def _fake_http(mod, *, meta: dict | None, tar: bytes | None):
    """按 URL 分发假响应；meta=None 模拟网关不可达。"""
    def _get(url: str, timeout: int):  # noqa: ARG001
        if url.endswith("plugin-version.json"):
            return json.dumps(meta).encode("utf-8") if meta is not None else None
        if url.endswith(".tar.gz"):
            return tar
        return None

    mod.http_get = _get


def _serve_new(mod, version: str = "0.1.11") -> bytes:
    tar = _plugin_payload(version)
    _fake_http(mod, meta={"version": version, "sha256": hashlib.sha256(tar).hexdigest()}, tar=tar)
    return tar


def _run(mod, args: list[str], home: Path, plugin_dir: Path, gateway: str = GATEWAY) -> int:
    return mod.main([*args, "--vangogh-home", str(home), "--plugin-dir", str(plugin_dir),
                     "--gateway-url", gateway])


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
    assert _ver(plugin_dir) == "0.1.10"


def test_missing_sha256_refuses_update(updater, env: Path, tmp_path: Path):
    """服务端没给 sha256 就无法校验，宁可不更新。"""
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _fake_http(updater, meta={"version": "0.1.11"}, tar=_plugin_payload("0.1.11"))

    assert _run(updater, ["--now"], env, plugin_dir) == 0
    assert _ver(plugin_dir) == "0.1.10"


@pytest.mark.parametrize("gateway", ["http://gw.test", "http://10.0.0.5:8089"])
def test_plain_http_gateway_refused(updater, env: Path, tmp_path: Path, gateway: str):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _serve_new(updater)

    assert _run(updater, ["--now"], env, plugin_dir, gateway=gateway) == 0
    assert _ver(plugin_dir) == "0.1.10"


def test_localhost_http_allowed_for_dev(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _serve_new(updater)

    assert _run(updater, ["--now"], env, plugin_dir, gateway="http://127.0.0.1:8089") == 0
    assert _ver(plugin_dir) == "0.1.11"


def test_incomplete_archive_aborts(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    tar = _plugin_payload("0.1.11", drop=".mcp.json")
    _fake_http(updater, meta={"version": "0.1.11", "sha256": hashlib.sha256(tar).hexdigest()}, tar=tar)

    assert _run(updater, ["--prepare"], env, plugin_dir) == 0
    assert not (env / ".staging" / "claude.ready.json").exists()
    assert _ver(plugin_dir) == "0.1.10"


def test_manual_update_failure_exits_nonzero(updater, env: Path, tmp_path: Path):
    """手动更新时包有问题要让调用方看得出来；自动路径和「已是最新」仍是 0。"""
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    tar = _plugin_payload("0.1.11", drop=".mcp.json")
    _fake_http(updater, meta={"version": "0.1.11", "sha256": hashlib.sha256(tar).hexdigest()}, tar=tar)
    assert _run(updater, ["--now"], env, plugin_dir) == 1
    assert _run(updater, ["--auto"], env, plugin_dir) == 0
    assert _ver(plugin_dir) == "0.1.10"
    _fake_http(updater, meta={"version": "0.1.10"}, tar=b"")
    assert _run(updater, ["--now"], env, plugin_dir) == 0


def test_archive_without_headers_helper_rejected(updater, env: Path, tmp_path: Path):
    """缺 mcp_headers.sh 的包换上后 MCP 请求不带 token，必须和缺别的关键文件一样拒绝。"""
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    tar = _plugin_payload("0.1.11", drop="scripts/mcp_headers.sh")
    _fake_http(updater, meta={"version": "0.1.11", "sha256": hashlib.sha256(tar).hexdigest()}, tar=tar)

    assert _run(updater, ["--now"], env, plugin_dir) == 1  # 手动更新遇到坏包要报失败
    assert _ver(plugin_dir) == "0.1.10"


def test_required_file_lists_agree(updater):
    """自更新、macOS/Linux 安装器、Windows 安装器三份「必需文件」清单必须一致。"""
    scripts = REPO_ROOT / "plugins" / "claude-code" / "vangogh" / "scripts"
    required = set(updater.KINDS["claude"]["required"])
    sh = (scripts / "install-desktop.sh").read_text(encoding="utf-8")
    block = sh[sh.index("# 健全性检查"):sh.index("解压不完整")]
    sh_list = {tok.rstrip(";") for tok in block.replace("\\", " ").split()
               if tok.rstrip(";").endswith((".json", ".md", ".py", ".sh"))}
    ps = (scripts / "install-desktop.ps1").read_text(encoding="utf-8")
    block = ps[ps.rindex("foreach ($f in @(", 0, ps.index("解压不完整")):ps.index("解压不完整")]
    ps_list = {m.replace("\\", "/") for m in __import__("re").findall(r'"([^"$]+)"', block)}
    assert sh_list == required, (sh_list ^ required)
    assert ps_list == required, (ps_list ^ required)


@pytest.mark.parametrize("flag", ["--auto", "--now"])
def test_never_downgrades(updater, env: Path, tmp_path: Path, flag: str, capsys):
    """服务端版本比本地低时不降级。0.1.9 < 0.1.10 按数字比，不按字符串比。"""
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _serve_new(updater, "0.1.9")

    assert _run(updater, [flag], env, plugin_dir) == 0
    assert _ver(plugin_dir) == "0.1.10"
    assert not (env / ".staging" / "claude.ready.json").exists()
    assert ("不降级" in capsys.readouterr().err) == (flag == "--now")


def test_unparseable_version_is_not_installed(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _serve_new(updater, "latest")
    assert _run(updater, ["--auto"], env, plugin_dir) == 0
    assert _ver(plugin_dir) == "0.1.10"


def test_stale_ready_is_discarded_after_reinstall(updater, env: Path, tmp_path: Path):
    """待生效包准备好之后用户重装成了更新的版本：残留包不能把插件换回去。"""
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _serve_new(updater)
    assert _run(updater, ["--prepare"], env, plugin_dir) == 0
    staging = Path(json.loads((env / ".staging" / "claude.ready.json").read_text())["path"])
    (plugin_dir / ".claude-plugin" / "plugin.json").write_text(_manifest("0.1.12"), encoding="utf-8")

    assert _run(updater, ["--apply-if-ready"], env, plugin_dir) == 0
    assert _ver(plugin_dir) == "0.1.12"
    assert not (env / ".staging" / "claude.ready.json").exists() and not staging.exists()
    assert not (env / "cache" / "update-notice.txt").exists()


def test_rollback_failure_keeps_plugin_in_place(updater, env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """回滚第二步改名失败时要把第一步改回去，插件目录不能消失。"""
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _serve_new(updater)
    assert _run(updater, ["--now"], env, plugin_dir) == 0
    prev = plugin_dir.parent / "plugin.prev"
    real_rename = os.rename

    def flaky(src, dst):
        if Path(src) == prev:
            raise PermissionError(1, "Operation not permitted")
        return real_rename(src, dst)

    monkeypatch.setattr(updater.os, "rename", flaky)
    assert _run(updater, ["--rollback"], env, plugin_dir) == 1
    assert _ver(plugin_dir) == "0.1.11" and prev.is_dir()
    assert not (plugin_dir.parent / "plugin.rollback-tmp").exists()


def test_source_checkout_is_never_touched(updater, env: Path, tmp_path: Path):
    """从源码树（git 工作树）跑时不做自更新，否则源码目录会被改名成 .prev。"""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    plugin_dir = _install_plugin(repo, "0.1.10")
    _serve_new(updater)

    assert _run(updater, ["--auto"], env, plugin_dir) == 0
    assert _run(updater, ["--now"], env, plugin_dir) == 1
    assert _ver(plugin_dir) == "0.1.10" and not (repo / "plugin.prev").exists()
    # 装在 VANGOGH_HOME 下的正式副本不受影响，即使主目录本身是个 git 仓库
    (env / ".git").mkdir()
    installed = _install_plugin(env, "0.1.10")
    assert _run(updater, ["--auto"], env, installed) == 0
    assert _ver(installed) == "0.1.11"


def test_package_without_official_manifest_rejected(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    tar = _plugin_payload("0.1.11", drop=".claude-plugin/plugin.json")
    _fake_http(updater, meta={"version": "0.1.11", "sha256": hashlib.sha256(tar).hexdigest()}, tar=tar)

    assert _run(updater, ["--now"], env, plugin_dir) == 1  # 手动更新遇到坏包要报失败
    assert _ver(plugin_dir) == "0.1.10"


def test_prepare_then_apply_swaps_directory(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _serve_new(updater)

    assert _run(updater, ["--prepare"], env, plugin_dir) == 0
    ready = json.loads((env / ".staging" / "claude.ready.json").read_text())
    assert ready["version"] == "0.1.11"
    # prepare 只准备，不动现役目录
    assert _ver(plugin_dir) == "0.1.10"

    assert _run(updater, ["--apply-if-ready"], env, plugin_dir) == 0
    assert _ver(plugin_dir) == "0.1.11"
    assert (plugin_dir.parent / "plugin.prev").is_dir()
    assert not (env / ".staging" / "claude.ready.json").exists()
    notice = (env / "cache" / "update-notice.txt").read_text(encoding="utf-8")
    assert "0.1.10 → 0.1.11" in notice


def test_auto_swaps_in_same_session_and_says_restart(updater, env: Path, tmp_path: Path):
    """--auto 当场换上并留提示，本轮会话就能告诉用户（以前要隔一个会话才换）。"""
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _serve_new(updater)

    assert _run(updater, ["--auto"], env, plugin_dir) == 0
    assert _ver(plugin_dir) == "0.1.11"
    notice = (env / "cache" / "update-notice.txt").read_text(encoding="utf-8")
    assert "完全退出并重新打开" in notice
    # 首行标记告诉 session-start.sh：这是「已换上、只差重启」，要让 AI 停下来请用户选
    assert notice.splitlines()[0] == updater.APPLIED_MARK


def test_legacy_install_upgrades(updater, env: Path, tmp_path: Path):
    """旧版安装只有根目录 plugin.json：照样能读到本地版本并升级。"""
    plugin_dir = _install_plugin(tmp_path, "0.1.10", legacy=True)
    _serve_new(updater)

    assert _run(updater, ["--now"], env, plugin_dir) == 0
    assert json.loads((plugin_dir / ".claude-plugin" / "plugin.json").read_text())["version"] == "0.1.11"


def test_prebake_carries_role_skills(updater, env: Path, tmp_path: Path):
    """角色技能生成在插件目录里，换目录时要一起带过去。"""
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    role = plugin_dir / "skills" / "vangogh-role-demo"
    role.mkdir(parents=True)
    (role / "SKILL.md").write_text("---\nname: demo\n---\n", encoding="utf-8")
    (role / ".vangogh-generated").write_text("x", encoding="utf-8")
    _serve_new(updater)

    assert _run(updater, ["--now"], env, plugin_dir) == 0
    assert (plugin_dir / "skills" / "vangogh-role-demo" / "SKILL.md").is_file()


def test_apply_rejects_broken_staging(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _serve_new(updater)
    assert _run(updater, ["--prepare"], env, plugin_dir) == 0

    staging = Path(json.loads((env / ".staging" / "claude.ready.json").read_text())["path"])
    (staging / ".mcp.json").unlink()

    assert _run(updater, ["--apply-if-ready"], env, plugin_dir) == 0
    assert _ver(plugin_dir) == "0.1.10"
    assert not staging.exists()


def test_auto_update_switch_off(updater, env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _serve_new(updater)
    monkeypatch.setenv("VANGOGH_AUTO_UPDATE", "0")

    assert _run(updater, ["--prepare"], env, plugin_dir) == 0
    assert _run(updater, ["--auto"], env, plugin_dir) == 0
    assert not (env / ".staging" / "claude.ready.json").exists()
    assert _ver(plugin_dir) == "0.1.10"

    # 手动路径不受开关限制
    assert _run(updater, ["--now"], env, plugin_dir) == 0
    assert _ver(plugin_dir) == "0.1.11"


def test_check_is_read_only(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _serve_new(updater)

    assert _run(updater, ["--check"], env, plugin_dir) == 0
    assert _ver(plugin_dir) == "0.1.10"
    assert not (env / ".staging" / "claude.ready.json").exists()


def test_rollback_restores_previous_and_skips_that_version(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _serve_new(updater)
    assert _run(updater, ["--now"], env, plugin_dir) == 0
    assert _ver(plugin_dir) == "0.1.11"

    assert _run(updater, ["--rollback"], env, plugin_dir) == 0
    assert _ver(plugin_dir) == "0.1.10"

    # 回滚过的版本：自动更新不再升回去
    assert _run(updater, ["--auto"], env, plugin_dir) == 0
    assert _ver(plugin_dir) == "0.1.10"
    # 服务端发了别的版本：自动更新恢复
    _serve_new(updater, "0.1.12")
    assert _run(updater, ["--auto"], env, plugin_dir) == 0
    assert _ver(plugin_dir) == "0.1.12"


def test_manual_update_ignores_skip(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    updater.remember_skip(env, "claude", "0.1.11")
    _serve_new(updater)

    assert _run(updater, ["--auto"], env, plugin_dir) == 0
    assert _ver(plugin_dir) == "0.1.10"
    assert _run(updater, ["--now"], env, plugin_dir) == 0
    assert _ver(plugin_dir) == "0.1.11"


def test_lock_held_by_other_window_skips(updater, env: Path, tmp_path: Path):
    """另一个窗口正在更新：自动路径直接跳过，不等也不动文件；手动回滚报失败。"""
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _serve_new(updater)

    with updater.update_lock(env) as got:
        assert got
        # 同进程里再开一个句柄去抢：flock 按打开的文件描述符算，第二个句柄拿不到
        assert _run(updater, ["--auto"], env, plugin_dir) == 0
        assert _ver(plugin_dir) == "0.1.10"
        assert _run(updater, ["--rollback"], env, plugin_dir) == 1


def test_orphan_staging_pruned_but_ready_kept(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _serve_new(updater)
    assert _run(updater, ["--prepare"], env, plugin_dir) == 0
    ready_dir = Path(json.loads((env / ".staging" / "claude.ready.json").read_text())["path"])

    orphan = env / ".staging" / "claude-0.0.1"
    orphan.mkdir()
    old = 1_000_000_000
    os.utime(orphan, (old, old))
    os.utime(ready_dir, (old, old))

    updater.prune_orphan_staging(env, "claude", ready_dir)
    assert not orphan.exists()
    assert ready_dir.is_dir()


def test_gateway_unreachable_is_noop(updater, env: Path, tmp_path: Path):
    plugin_dir = _install_plugin(tmp_path, "0.1.10")
    _fake_http(updater, meta=None, tar=None)

    assert _run(updater, ["--prepare"], env, plugin_dir) == 0
    assert _ver(plugin_dir) == "0.1.10"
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
