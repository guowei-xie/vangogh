"""Codex 客户端的 Windows 分支：本机（mac/linux）上用假的 msvcrt 与平台开关覆盖。

真机行为仍需在 Windows 上实测；这里守住「Windows 分支不碰 Unix 专有模块」和
「mac/linux 分支保持原样」两条。
"""

import ast
import importlib
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugins/codex/vangogh"
SCRIPTS = PLUGIN / "scripts"


def _local_config(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return importlib.import_module("local_config")


class FakeMsvcrt(types.ModuleType):
    LK_NBLCK = 2
    LK_UNLCK = 0

    def __init__(self, busy=0):
        super().__init__("msvcrt")
        self.busy = busy  # 前几次加锁失败，模拟别的进程占着锁
        self.calls = []

    def locking(self, fd, mode, nbytes):
        self.calls.append((mode, nbytes))
        if mode == self.LK_NBLCK and self.busy:
            self.busy -= 1
            raise OSError(36, "Resource deadlock avoided")


def test_unix_scripts_never_import_fcntl_unconditionally():
    """Windows 的 Python 没有 fcntl：模块顶层无条件 import fcntl 会让安装器一启动就退出。"""
    for script in SCRIPTS.glob("*.py"):
        tree = ast.parse(script.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Import):
                names = {alias.name for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                names = {node.module or ""}
            else:
                continue
            assert not names & {"fcntl", "termios", "pwd", "grp", "resource"}, script.name


def test_file_lock_uses_msvcrt_on_windows(monkeypatch, tmp_path):
    config = _local_config(monkeypatch)
    fake = FakeMsvcrt(busy=2)
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    monkeypatch.setitem(sys.modules, "fcntl", None)  # 模拟 Windows：import fcntl 会失败
    monkeypatch.setattr(config, "WINDOWS", True)
    monkeypatch.setattr(config.time, "sleep", lambda _s: None)
    with config.file_lock(tmp_path / "sub" / ".lock"):
        assert (tmp_path / "sub" / ".lock").is_file()
    assert fake.calls == [(2, 1), (2, 1), (2, 1), (0, 1)]


def test_file_lock_gives_up_with_clear_error_on_windows(monkeypatch, tmp_path):
    config = _local_config(monkeypatch)
    monkeypatch.setitem(sys.modules, "msvcrt", FakeMsvcrt(busy=10**9))
    monkeypatch.setattr(config, "WINDOWS", True)
    monkeypatch.setattr(config, "LOCK_WAIT_SEC", 0)
    monkeypatch.setattr(config.time, "sleep", lambda _s: None)
    with pytest.raises(OSError, match="等待锁"), config.file_lock(tmp_path / ".lock"):
        pass


@pytest.mark.skipif(sys.platform == "win32", reason="flock")
def test_file_lock_still_flocks_on_unix(monkeypatch, tmp_path):
    import fcntl

    config = _local_config(monkeypatch)
    seen = []
    monkeypatch.setattr(fcntl, "flock", lambda handle, op: seen.append(op))
    with config.file_lock(tmp_path / ".lock"):
        pass
    assert seen == [fcntl.LOCK_EX]


def _run(tmp_path, *args, payload=None, raw=None):
    import json
    import os
    import subprocess

    return subprocess.run(
        [sys.executable, str(SCRIPTS / "vangogh_codex.py"), *args],
        env={**os.environ, "VANGOGH_HOME": str(tmp_path)}, cwd=tmp_path, text=True,
        input=raw if raw is not None else json.dumps(payload), capture_output=True, check=False,
    )


def test_hooks_keep_mac_command_and_add_windows_override():
    import json

    hooks = json.loads((PLUGIN / "hooks/hooks.json").read_text(encoding="utf-8"))["hooks"]
    hook = hooks["SessionStart"][0]["hooks"][0]
    assert hook["command"] == '/bin/sh "${PLUGIN_ROOT}/scripts/vangogh.sh" session-start'
    # 安装器在 Windows 上把开头的 python 换成安装时的解释器绝对路径
    assert hook["commandWindows"] == 'python "${PLUGIN_ROOT}\\scripts\\vangogh_codex.py" session-start'


def test_installer_pins_windows_hooks_to_install_interpreter(monkeypatch, tmp_path):
    import json
    import shutil

    monkeypatch.syspath_prepend(str(SCRIPTS))
    install = importlib.import_module("install")
    monkeypatch.setattr(install, "WINDOWS", True)
    monkeypatch.setattr(install.sys, "executable", r"C:\Program Files\Python312\python.exe")
    shutil.copytree(PLUGIN / "hooks", tmp_path / "hooks")
    install.pin_windows_hooks(tmp_path)
    hooks = json.loads((tmp_path / "hooks/hooks.json").read_text(encoding="utf-8"))["hooks"]
    hook = hooks["SessionStart"][0]["hooks"][0]
    assert hook["commandWindows"] == (
        '& "C:\\Program Files\\Python312\\python.exe" "${PLUGIN_ROOT}\\scripts\\vangogh_codex.py" session-start')
    assert hook["command"].startswith("/bin/sh ")


def test_installer_headers_helper_per_platform(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    install = importlib.import_module("install")
    plugin = tmp_path / "plugin"
    unix = install.headers_helper(plugin, "https://example.invalid")
    assert unix.startswith("/usr/bin/env VANGOGH_HOME=") and "/bin/sh" in unix and unix.endswith("https://example.invalid")
    monkeypatch.setattr(install, "WINDOWS", True)
    monkeypatch.setattr(install.sys, "executable", r"C:\Py\python.exe")
    windows = install.headers_helper(plugin, "https://example.invalid")
    # cmd /C 执行、环境里没有 HOME/VANGOGH_HOME：解释器、VANGOGH_HOME 都是绝对路径，每段都加引号
    assert windows == (f'"C:\\Py\\python.exe" "-I" "{plugin / "scripts" / "headers.py"}" '
                       f'"--home" "{install.HOME}" "https://example.invalid"')
    with pytest.raises(ValueError):
        install.windows_quote('bad"path')


def test_windows_headers_helper_matches_shell_helper(tmp_path):
    import json
    import subprocess

    state = tmp_path / "codex"
    state.mkdir()
    (state / "gateway").write_text("https://example.invalid/subpath\r\n")
    (tmp_path / "token").write_text("fictional-token\r\n")
    command = [sys.executable, "-I", str(SCRIPTS / "headers.py"), "--home", str(tmp_path)]
    result = subprocess.run([*command, "https://example.invalid/subpath"], env={},
                            text=True, capture_output=True, check=True)
    version = json.loads((PLUGIN / ".codex-plugin/plugin.json").read_text())["version"]
    assert json.loads(result.stdout) == {
        "Authorization": "Bearer fictional-token", "X-Vangogh-Client": f"vangogh-codex/{version}",
    }
    other = subprocess.run([*command, "https://other.invalid"], env={}, text=True, capture_output=True)
    assert other.returncode != 0 and "fictional-token" not in other.stdout + other.stderr


def test_hook_output_is_ascii_only(monkeypatch, capsys):
    import json

    monkeypatch.syspath_prepend(str(SCRIPTS))
    command = importlib.import_module("vangogh_codex")
    command.hook_output("SessionStart", additionalContext="本机装有 vangogh 插件")
    out = capsys.readouterr().out
    assert out.isascii()
    assert json.loads(out)["hookSpecificOutput"]["additionalContext"] == "本机装有 vangogh 插件"


def test_input_file_replaces_stdin(tmp_path):
    import json

    state = tmp_path / "codex"
    state.mkdir()
    (state / "gateway").write_text("http://127.0.0.1:13089")
    (tmp_path / "token").write_text("fictional-token")
    draft = tmp_path / "草稿.json"
    # 带 BOM：Windows 记事本 / PowerShell 5.1 的 Out-File 常写出 BOM
    draft.write_text(json.dumps({
        "role_code": "synthetic-role",
        "candidates": [{"id": "1", "category": "metric", "summary": "口径缺口"}],
    }, ensure_ascii=False), encoding="utf-8-sig")
    result = _run(tmp_path, "feedback", "draft", "trial-1", "--input-file", str(draft), raw="")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["candidates"][0]["summary"] == "口径缺口"
    missing = _run(tmp_path, "feedback", "draft", "trial-2", "--input-file", raw="")
    assert missing.returncode == 1 and "--input-file" in missing.stderr


def test_local_notes_tell_windows_how_to_call_the_plugin(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    roles = importlib.import_module("roles")
    config = importlib.import_module("local_config")
    monkeypatch.setattr(roles, "HOME", tmp_path)
    collector = tmp_path / "missing.md"
    assert not any("本机是 Windows" in note for note in roles.local_notes(collector, False, False).all())
    monkeypatch.setattr(roles, "WINDOWS", True)
    monkeypatch.setattr(config, "WINDOWS", True)
    notes = roles.local_notes(collector, False, False).all()
    windows = [note for note in notes if note.startswith("本机是 Windows")]
    assert windows and "vangogh.cmd" in windows[0] and "--input-file" in windows[0]


def test_windows_launcher_is_ascii_crlf():
    data = (SCRIPTS / "vangogh.cmd").read_bytes()
    assert data.isascii()
    assert b"\n" not in data.replace(b"\r\n", b"")
    assert b'"%~dp0vangogh_codex.py" %*' in data


def test_skills_give_both_platform_commands():
    for skill in (PLUGIN / "skills").glob("*/SKILL.md"):
        text = skill.read_text(encoding="utf-8")
        if "插件命令" in text:
            assert '/bin/sh "<插件根>/scripts/vangogh.sh"' in text, skill
            assert '& "<插件根>\\scripts\\vangogh.cmd"' in text, skill
        assert "`/bin/sh \"<插件根>/scripts/vangogh.sh\" " not in text, skill
