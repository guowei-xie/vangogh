"""Codex 客户端：角色注册成用户级技能（$CODEX_HOME/skills）与一键安装 / 更新（codex_setup）。"""

import hashlib
import importlib
import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "plugins/codex/vangogh/scripts"
URL, SECRET = "https://example.invalid", "fictional-token"


def _roles(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    roles = importlib.import_module("roles")
    monkeypatch.setattr(roles, "HOME", tmp_path)
    monkeypatch.setattr(roles, "CACHE", tmp_path / "cache/codex")
    return roles


def _manifest(roles, code, prompt="角色提示词", **extra):
    path = roles.role_dir(roles.connection_cache(URL, SECRET), code)
    path.mkdir(parents=True, exist_ok=True)
    (path / "manifest.json").write_text(json.dumps(
        {"role": code, "version": "1", "system_prompt": prompt, **extra}, ensure_ascii=False), encoding="utf-8")
    return path / "manifest.json"


def _skills():
    return Path(os.environ["CODEX_HOME"]) / "skills"


def test_role_skills_written_to_codex_home_with_local_notes(monkeypatch, tmp_path):
    roles = _roles(monkeypatch, tmp_path)
    manifest = _manifest(roles, "ecom-ops", "你是 电商经营分析师", name="电商经营", description="GMV 与复购诊断")
    notes = roles.Notes(["取数偏好 XYZ"], ["采集规则 ABC"])
    assert roles.write_role_skills([manifest], notes) == ["vangogh-role-ecom-ops"]
    skill = (_skills() / "vangogh-role-ecom-ops" / "SKILL.md").read_text(encoding="utf-8")
    assert skill.startswith("---\nname: vangogh-role-ecom-ops\ndescription: ")
    assert "你是 电商经营分析师" in skill and "role_code 一律用 `ecom-ops`" in skill
    assert str(manifest.parent / "references") in skill and "methods" in skill and "export --role ecom-ops" in skill
    assert "## 本机说明" in skill and "取数偏好 XYZ" in skill and "采集规则 ABC" in skill
    assert (_skills() / "vangogh-role-ecom-ops" / ".vangogh-generated").is_file()


def test_role_skills_prune_revoked_and_keep_user_skills(monkeypatch, tmp_path):
    roles = _roles(monkeypatch, tmp_path)
    keep, gone = _manifest(roles, "keep"), _manifest(roles, "gone")
    notes = roles.Notes([], [])
    roles.write_role_skills([keep, gone], notes)
    mine = _skills() / "vangogh-role-mine"  # 用户自己建的同前缀技能：没有标记，不能动
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text("mine", encoding="utf-8")
    other = _skills() / "unrelated"
    other.mkdir()
    roles.write_role_skills([keep], notes)
    assert (_skills() / "vangogh-role-keep").is_dir()
    assert not (_skills() / "vangogh-role-gone").exists()
    assert (mine / "SKILL.md").read_text(encoding="utf-8") == "mine" and other.is_dir()
    # 与角色同名但不是插件生成的目录：跳过，不覆盖
    _manifest(roles, "mine")
    roles.write_role_skills([keep, roles.role_dir(roles.connection_cache(URL, SECRET), "mine") / "manifest.json"], notes)
    assert (mine / "SKILL.md").read_text(encoding="utf-8") == "mine"


def test_role_skill_name_fits_codex_limit_and_bad_codes_skipped(monkeypatch, tmp_path):
    roles = _roles(monkeypatch, tmp_path)
    long_a, long_b = "a" * 100, "a" * 99 + "b"
    names = roles.write_role_skills([_manifest(roles, long_a), _manifest(roles, long_b)], roles.Notes([], []))
    assert len(names) == 2 and all(len(name) <= 64 for name in names)
    bad = tmp_path / "bad" / "manifest.json"
    bad.parent.mkdir()
    bad.write_text(json.dumps({"role": "../escape", "version": "1"}), encoding="utf-8")
    assert roles.write_role_skills([bad], roles.Notes([], [])) == []


def test_sync_writes_skills_and_ask_output_shares_notes(monkeypatch, tmp_path):
    roles = _roles(monkeypatch, tmp_path)
    (tmp_path / "preferences.md").write_text("偏好标记 XYZ", encoding="utf-8")
    manifest = _manifest(roles, "r1")
    monkeypatch.setattr(roles, "fetch_roles", lambda *a: [manifest])
    monkeypatch.setattr(roles, "get_tool", lambda *a, **kw: {})
    context, offline = roles.sync_ex(URL, SECRET, ROOT / "plugins/_shared", ["## 客户端更新\n可更新至 9.9.9"])
    skill = (_skills() / "vangogh-role-r1" / "SKILL.md").read_text(encoding="utf-8")
    assert not offline
    for text in ("偏好标记 XYZ", "可更新至 9.9.9"):
        assert text in context and text in skill


def test_sync_survives_unwritable_skills_dir(monkeypatch, tmp_path, capsys):
    """在 Codex 沙箱里跑 vangogh-ask 时可能写不了 ~/.codex：照常输出，只在 stderr 说一声。"""
    roles = _roles(monkeypatch, tmp_path)
    manifest = _manifest(roles, "r1")
    monkeypatch.setattr(roles, "fetch_roles", lambda *a: [manifest])
    monkeypatch.setattr(roles, "get_tool", lambda *a, **kw: {})

    def denied(*_a):
        raise PermissionError("sandbox")

    monkeypatch.setattr(roles, "write_role_skills", denied)
    context, _ = roles.sync_ex(URL, SECRET, ROOT / "plugins/_shared")
    assert "角色 r1" in context and "角色技能未更新" in capsys.readouterr().err


# ---------- codex_setup：一键安装 / update --apply ----------

def _setup(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return importlib.import_module("codex_setup")


def _package(members):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for info, data in members:
            tar.addfile(info, io.BytesIO(data) if data is not None else None)
    return buffer.getvalue()


def _file(name, data=b"x"):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    return info, data


def _good_package():
    return _package([
        _file("vangogh/.codex-plugin/plugin.json", b'{"version": "9.9.9"}'),
        _file("vangogh/scripts/vangogh_codex.py", b"print('fake')"),
    ])


def _serve(monkeypatch, setup, package, sha=None):
    meta = json.dumps({"version": "9.9.9", "sha256": sha or hashlib.sha256(package).hexdigest()}).encode()
    fetched = []

    def fetch(url):
        fetched.append(url)
        return meta if url.endswith("plugin-version.json") else package

    monkeypatch.setattr(setup, "fetch", fetch)
    return fetched


def test_setup_installs_from_verified_package(monkeypatch, tmp_path):
    setup = _setup(monkeypatch)
    monkeypatch.setenv("VANGOGH_HOME", str(tmp_path))
    (tmp_path / "token").write_text("fictional-token\n", encoding="utf-8")
    fetched = _serve(monkeypatch, setup, _good_package())
    calls = []
    monkeypatch.setattr(setup.subprocess, "run", lambda cmd, check: calls.append(cmd))
    assert setup.fetch_and_install("https://gw.example/vangogh/") == 0
    assert fetched[0] == "https://gw.example/vangogh/download/codex-plugin/plugin-version.json"
    assert len(calls) == 1, "已有 token：只装插件，不再提示输入"
    assert calls[0][0] == sys.executable and calls[0][2:] == ["install", "https://gw.example/vangogh"]
    assert calls[0][1].endswith(os.path.join("vangogh", "scripts", "vangogh_codex.py"))


def test_setup_refuses_checksum_mismatch(monkeypatch):
    setup = _setup(monkeypatch)
    _serve(monkeypatch, setup, _good_package(), sha="0" * 64)
    monkeypatch.setattr(setup.subprocess, "run", lambda *a, **kw: pytest.fail("不应安装"))
    with pytest.raises(ValueError, match="SHA-256"):
        setup.fetch_and_install("https://gw.example")


@pytest.mark.parametrize("member", [
    _file("../evil.txt"),
    _file("/abs/evil.txt"),
    (lambda info: (setattr(info, "type", tarfile.SYMTYPE), setattr(info, "linkname", "/etc/passwd"), (info, None))[-1])(
        tarfile.TarInfo("vangogh/link")),
])
def test_setup_rejects_unsafe_tar_members(monkeypatch, member):
    setup = _setup(monkeypatch)
    _serve(monkeypatch, setup, _package([*([_file("vangogh/scripts/vangogh_codex.py")]), member]))
    monkeypatch.setattr(setup.subprocess, "run", lambda *a, **kw: pytest.fail("不应安装"))
    with pytest.raises(ValueError, match="不安全"):
        setup.fetch_and_install("https://gw.example")


@pytest.mark.parametrize("gateway", ["<gateway_url>", "http://gw.example", "ftp://gw.example", ""])
def test_setup_requires_https_gateway(monkeypatch, gateway):
    setup = _setup(monkeypatch)
    with pytest.raises(ValueError, match="网关地址"):
        setup.check_gateway(gateway)
    assert setup.check_gateway("http://127.0.0.1:8089/") == "http://127.0.0.1:8089"


def test_setup_runs_standalone_isolated():
    """一键安装时 codex_setup.py 是单独下载、以 python -I 运行的：不能依赖同目录模块。"""
    result = subprocess.run([sys.executable, "-I", str(SCRIPTS / "codex_setup.py"), "--gateway", "<gateway_url>"],
                            capture_output=True, text=True, cwd="/", check=False)
    assert result.returncode == 1 and "网关地址" in result.stdout


def test_update_apply_dispatches_to_setup(tmp_path):
    state = tmp_path / "codex"
    state.mkdir()
    (state / "gateway").write_text("http://127.0.0.1:9")
    env = {**os.environ, "VANGOGH_HOME": str(tmp_path)}
    result = subprocess.run([sys.executable, str(SCRIPTS / "vangogh_codex.py"), "update", "--apply"], env=env,
                            capture_output=True, text=True, check=False)
    # 端口 9 连不上：走到了 codex_setup 的下载，失败时非 0 退出
    assert result.returncode != 0 and "127.0.0.1:9" in result.stdout + result.stderr
    bad = subprocess.run([sys.executable, str(SCRIPTS / "vangogh_codex.py"), "update", "--bogus"], env=env,
                         capture_output=True, text=True, check=False)
    assert bad.returncode == 1 and "update [--apply]" in bad.stderr


def test_installer_scripts_are_published_and_safe():
    sh = (SCRIPTS / "install-codex.sh").read_text(encoding="utf-8")
    ps1 = (SCRIPTS / "install-codex.ps1").read_bytes()
    assert "<gateway_url>" in sh and "codex_setup.py" in sh and '-I "${work}/codex_setup.py"' in sh
    assert ps1.isascii() and not ps1.startswith(b"\xef\xbb\xbf"), "irm | iex 下 BOM 会成为语法错误"
    assert b"\n" not in ps1.replace(b"\r\n", b"")
    build = (ROOT / "scripts/build_plugin_release.sh").read_text(encoding="utf-8")
    assert "scripts/install-codex.sh scripts/install-codex.ps1 scripts/codex_setup.py" in build


# ---------- token-set --stdin：没有终端的用户把 token 交给 Codex 代装 ----------

def _command(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    command = importlib.import_module("vangogh_codex")
    monkeypatch.setattr(command, "HOME", tmp_path)
    monkeypatch.setattr(command, "STATE", tmp_path / "codex")
    monkeypatch.setattr(command, "prune_connections", lambda *_a: None)
    return command


def test_token_set_stdin_validates_then_writes(monkeypatch, tmp_path, capsys):
    command = _command(monkeypatch, tmp_path)
    seen = []
    monkeypatch.setattr(command, "get_tool", lambda url, secret, name, payload: seen.append(secret) or [])
    monkeypatch.setattr(command.sys, "stdin", io.StringIO("fictional-token\r\n"))
    command.rotate_token(URL, ["--stdin"])
    assert seen == ["fictional-token"], "写入前先向网关验证"
    assert (tmp_path / "token").read_text(encoding="utf-8").strip() == "fictional-token"
    assert "fictional-token" not in capsys.readouterr().out


def test_token_set_stdin_rejects_bad_or_unverified_token(monkeypatch, tmp_path):
    command = _command(monkeypatch, tmp_path)
    monkeypatch.setattr(command.sys, "stdin", io.StringIO("bad token!"))
    with pytest.raises(ValueError, match="格式"):
        command.rotate_token(URL, ["--stdin"])
    monkeypatch.setattr(command, "get_tool", lambda *a: {"error": "unauthorized"})
    monkeypatch.setattr(command.sys, "stdin", io.StringIO("fictional-token"))
    with pytest.raises(ValueError, match="验证失败"):
        command.rotate_token(URL, ["--stdin"])
    assert not (tmp_path / "token").exists()


def test_token_set_without_tty_points_to_stdin(monkeypatch, tmp_path):
    command = _command(monkeypatch, tmp_path)
    monkeypatch.setattr(command.sys, "stdin", io.StringIO(""))
    with pytest.raises(ValueError, match="--stdin"):
        command.rotate_token(URL, [])
    with pytest.raises(ValueError, match="用法"):
        command.rotate_token(URL, ["--bogus"])


def test_install_doc_leads_codex_to_assisted_install():
    doc = (ROOT / "plugins/codex/vangogh/INSTALL.md").read_text(encoding="utf-8")
    assisted = doc[doc.index("## 由 Codex 代装"):doc.index("## 自己在终端一键安装")]
    assert doc.index("## 由 Codex 代装") < doc.index("## 手动安装")
    for text in ("install-codex.ps1 | iex", "install-codex.sh", "token-set --stdin", "已有 token，沿用",
                 "还没有配置 token", "安装报告", "不要在回复里复述 token"):
        assert text in assisted, text
    # Windows 代装必须交给 Windows PowerShell 5.1：Codex 会话常是 PowerShell 7（.NET 9），
    # 在 CET 支持不全的 Windows 上一抛异常就崩（用户实测 "Your Windows doesn't fully support CET"）
    windows_line = next(line for line in assisted.splitlines() if "install-codex.ps1" in line)
    assert "powershell.exe -NoProfile -ExecutionPolicy Bypass -Command" in windows_line
    # 文档要 Codex 认的输出原文，必须与 codex_setup 实际打印的一致
    setup = (SCRIPTS / "codex_setup.py").read_text(encoding="utf-8")
    assert "已有 token，沿用" in setup and "还没有配置 token" in setup
