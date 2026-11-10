"""scripts/resolve_admin_base_url.py —— 安装文档里 `<admin_base_url>` 的取值。

回归的是一次真实事故：原实现 `parser.read([config.ini, config.dev.ini])` 一次读两个候选，
而 configparser 是**后读的覆盖先读的**，于是生产机上 dev 的 `127.0.0.1:8090` 盖掉了
config.ini 里正确的对外地址，运营 skill 的安装文档带着一个连不上的 admin 地址发了出去。
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "resolve_admin_base_url.py"

PUBLIC_GATEWAY = "https://analytics.example.com/vangogh"
PUBLIC_ADMIN = "https://analytics.example.com/vangogh"


@pytest.fixture()
def mod(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("VANGOGH_CONFIG", raising=False)
    monkeypatch.delenv("VANGOGH_RELEASE_ADMIN_BASE_URL", raising=False)
    spec = importlib.util.spec_from_file_location("resolve_admin_base_url", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_configs(root: Path, *, prod: str | None = None, dev: str | None = None,
                   admin_port: str = "") -> Path:
    cfg_dir = root / "deploy" / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    port_line = f"port = {admin_port}\n" if admin_port else ""
    if prod is not None:
        (cfg_dir / "config.ini").write_text(
            f"[admin]\n{port_line}\n[lark_notify]\nadmin_base_url = {prod}\n", encoding="utf-8"
        )
    if dev is not None:
        (cfg_dir / "config.dev.ini").write_text(
            f"[admin]\n{port_line}\n[lark_notify]\nadmin_base_url = {dev}\n", encoding="utf-8"
        )
    return root


def test_prod_config_wins_over_dev(mod, tmp_path: Path):
    """本次事故的回归：两份配置并存时，config.ini 必须赢。"""
    root = _write_configs(tmp_path, prod=PUBLIC_ADMIN, dev="http://127.0.0.1:8090")
    assert mod.resolve(PUBLIC_GATEWAY, root) == PUBLIC_ADMIN


def test_falls_back_to_dev_config(mod, tmp_path: Path):
    root = _write_configs(tmp_path, dev="http://127.0.0.1:8090")
    assert mod.resolve("http://127.0.0.1:8089", root) == "http://127.0.0.1:8090"


def test_derives_from_gateway_host_and_admin_port(mod, tmp_path: Path):
    """没配 admin_base_url 时用网关主机 + [admin] port（无反代直连拓扑）。"""
    cfg_dir = tmp_path / "deploy" / "config"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.ini").write_text("[admin]\nport = 18090\n", encoding="utf-8")
    assert mod.resolve("http://10.0.0.5:8089", tmp_path) == "http://10.0.0.5:18090"


def test_env_override_beats_everything(mod, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = _write_configs(tmp_path, prod=PUBLIC_ADMIN, dev="http://127.0.0.1:8090")
    monkeypatch.setenv("VANGOGH_RELEASE_ADMIN_BASE_URL", "https://override.example.com")
    assert mod.resolve(PUBLIC_GATEWAY, root) == "https://override.example.com"


def test_vangogh_config_pins_single_file(mod, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = _write_configs(tmp_path, prod=PUBLIC_ADMIN, dev="http://127.0.0.1:8090")
    monkeypatch.setenv("VANGOGH_CONFIG", str(root / "deploy" / "config" / "config.dev.ini"))
    assert mod.resolve(PUBLIC_GATEWAY, root) == "http://127.0.0.1:8090"


def test_public_gateway_with_loopback_admin_fails_the_build(mod, tmp_path: Path, capsys):
    """对外网关 + loopback admin：宁可发布失败，也不发出连不上的安装文档。"""
    root = _write_configs(tmp_path, dev="http://127.0.0.1:8090")
    rc = mod.main(["resolve_admin_base_url.py", PUBLIC_GATEWAY, str(root)])
    assert rc == 1
    captured = capsys.readouterr()
    assert "127.0.0.1:8090" in captured.err
    assert captured.out.strip() == ""


def test_local_gateway_with_loopback_admin_is_fine(mod, tmp_path: Path, capsys):
    """dev 场景两边都是 loopback，不该被保险丝拦下。"""
    root = _write_configs(tmp_path, dev="http://127.0.0.1:8090")
    rc = mod.main(["resolve_admin_base_url.py", "http://127.0.0.1:8089", str(root)])
    assert rc == 0
    assert capsys.readouterr().out.strip() == "http://127.0.0.1:8090"
