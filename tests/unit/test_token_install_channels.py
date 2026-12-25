"""签发 / 重置 token 时附带的安装渠道直链。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from vangogh.admin.services import plugin_build_svc


def _patch(monkeypatch: pytest.MonkeyPatch, tmp_path, gateway_url: str | None):
    fake = SimpleNamespace(
        server=SimpleNamespace(static_dir=str(tmp_path), gateway_url=gateway_url)
    )
    monkeypatch.setattr(plugin_build_svc, "get_config", lambda: fake)


def _touch_doc(tmp_path, channel: str) -> None:
    layout = plugin_build_svc.CHANNEL_LAYOUT[channel]
    d = tmp_path / "download" / layout["channel_dir"]
    d.mkdir(parents=True, exist_ok=True)
    (d / layout["install_doc_filename"]).write_text("doc", encoding="utf-8")


def test_channels_exclude_operate_skill_and_keep_order(monkeypatch, tmp_path):
    _patch(monkeypatch, tmp_path, "https://gw.example/vangogh/")
    chans = plugin_build_svc.install_channels_for_token()
    assert [c.channel for c in chans] == ["claude-code", "codex"]
    assert all(c.label for c in chans)


def test_url_only_when_gateway_configured_and_doc_built(monkeypatch, tmp_path):
    _patch(monkeypatch, tmp_path, "https://gw.example/vangogh/")
    assert all(  # 未构建
        c.install_doc_url is None for c in plugin_build_svc.install_channels_for_token()
    )

    _touch_doc(tmp_path, "claude-code")
    by = {c.channel: c for c in plugin_build_svc.install_channels_for_token()}
    assert (
        by["claude-code"].install_doc_url
        == "https://gw.example/vangogh/download/claude-plugin/INSTALL.md"
    )
    assert by["codex"].install_doc_url is None  # codex 未构建

    _patch(monkeypatch, tmp_path, None)
    assert all(
        c.install_doc_url is None for c in plugin_build_svc.install_channels_for_token()
    )


def test_pat_channels_only_operate_skill(monkeypatch, tmp_path):
    _touch_doc(tmp_path, "skill-vangogh-operate")
    _patch(monkeypatch, tmp_path, "https://gw.example/vangogh")
    chans = plugin_build_svc.install_channels_for_pat()
    assert [c.channel for c in chans] == ["skill-vangogh-operate"]
    assert (
        chans[0].install_doc_url
        == "https://gw.example/vangogh/download/skill-vangogh-operate/SKILL_INSTALL.md"
    )
