"""windows_compat 单元测试：mac/linux 默认 no-op；Windows 下强制 UTF-8 I/O。

也覆盖 read_text_utf8_bom 对 BOM 的剥离。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = REPO_ROOT / "plugins" / "_shared" / "windows_compat.py"


def load_module():
    spec = importlib.util.spec_from_file_location("windows_compat", MODULE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_read_text_utf8_bom_strips_bom(tmp_path: Path) -> None:
    mod = load_module()
    f = tmp_path / "with_bom.txt"
    f.write_bytes("﻿你好世界".encode("utf-8"))
    assert mod.read_text_utf8_bom(f) == "你好世界"


def test_read_text_utf8_bom_handles_plain_utf8(tmp_path: Path) -> None:
    mod = load_module()
    f = tmp_path / "plain.txt"
    f.write_text("你好世界", encoding="utf-8")
    assert mod.read_text_utf8_bom(f) == "你好世界"


def test_dump_json_no_bom_writes_lf_no_bom(tmp_path: Path) -> None:
    mod = load_module()
    f = tmp_path / "out.json"
    mod.dump_json_no_bom({"k": "中文"}, f)
    raw = f.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" not in raw
    assert "中文" in f.read_text(encoding="utf-8")


def test_force_utf8_io_is_noop_on_non_windows(monkeypatch) -> None:
    mod = load_module()
    monkeypatch.setattr(sys, "platform", "darwin")
    # 不应抛错，且不应调用 reconfigure（mac 上 stdout.reconfigure 即使存在也不该被触发）
    called = {"count": 0}

    class FakeStream:
        def reconfigure(self, **_kw):
            called["count"] += 1

    monkeypatch.setattr(sys, "stdout", FakeStream())
    monkeypatch.setattr(sys, "stderr", FakeStream())
    monkeypatch.setattr(sys, "stdin", FakeStream())
    mod.force_utf8_io()
    assert called["count"] == 0


def test_force_utf8_io_reconfigures_on_windows(monkeypatch) -> None:
    mod = load_module()
    monkeypatch.setattr(sys, "platform", "win32")
    seen = []

    class FakeStream:
        def reconfigure(self, **kw):
            seen.append(kw)

    monkeypatch.setattr(sys, "stdout", FakeStream())
    monkeypatch.setattr(sys, "stderr", FakeStream())
    monkeypatch.setattr(sys, "stdin", FakeStream())
    mod.force_utf8_io()
    assert len(seen) == 3
    for kw in seen:
        assert kw["encoding"] == "utf-8"
        assert kw["errors"] == "replace"


def test_force_utf8_io_handles_streams_without_reconfigure(monkeypatch) -> None:
    """部分 IO（如 IDLE）的 stream 无 reconfigure 方法，不应抛错。"""
    mod = load_module()
    monkeypatch.setattr(sys, "platform", "win32")

    class Bare:
        pass

    monkeypatch.setattr(sys, "stdout", Bare())
    monkeypatch.setattr(sys, "stderr", Bare())
    monkeypatch.setattr(sys, "stdin", Bare())
    mod.force_utf8_io()  # 不抛即通过


# ---- shell 侧：vangogh_detect_python ----

SHELL_COMPAT = REPO_ROOT / "plugins" / "_shared" / "windows_compat.sh"


def _fake_exe(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _detect(env: dict[str, str]):
    import subprocess

    return subprocess.run(["bash", "-c", f'. "{SHELL_COMPAT}"; vangogh_detect_python'],
                          capture_output=True, text=True, env=env, check=False)


def test_detect_python_is_literal_python3_off_windows(tmp_path: Path) -> None:
    """mac / linux 一律返回字面量 python3，不探测、不看 VANGOGH_PYTHON：命令形式不能因机器而异。"""
    res = _detect({"PATH": "/usr/bin:/bin", "VANGOGH_PYTHON": str(tmp_path / "other-python")})
    assert res.returncode == 0 and res.stdout.strip() == "python3"


def test_detect_python_rejects_store_stub_and_uses_py_launcher(tmp_path: Path) -> None:
    """Windows：python3 是应用商店占位程序（WindowsApps 下，无输出、退出码 49）时不能选它，改走 py -3。"""
    real = _fake_exe(tmp_path / "Python311" / "python.exe", 'echo "Python 3.11.9"')
    stub_dir = tmp_path / "WindowsApps"
    _fake_exe(stub_dir / "python3", "exit 49")
    _fake_exe(stub_dir / "python.exe", "exit 49")
    launcher = tmp_path / "launcher"
    _fake_exe(launcher / "py", f'echo "{real}"')
    env = {"PATH": f"{stub_dir}:{launcher}:/usr/bin:/bin", "WINDIR": "C:\\Windows"}
    res = _detect(env)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == str(real)


def test_detect_python_fails_with_guidance_when_only_stub(tmp_path: Path) -> None:
    """只有占位程序时要失败并给出引导，不能把占位程序交给下游（那样每条命令都静默失败）。"""
    stub_dir = tmp_path / "WindowsApps"
    _fake_exe(stub_dir / "python3", "exit 49")
    _fake_exe(tmp_path / "quiet" / "python.exe", "exit 49")  # 不在 WindowsApps 下、但同样没有版本输出
    env = {"PATH": f"{stub_dir}:{tmp_path / 'quiet'}:/bin", "WINDIR": "C:\\Windows"}
    res = _detect(env)
    assert res.returncode == 1 and res.stdout.strip() == ""
    assert "未找到可用 Python 解释器" in res.stderr
