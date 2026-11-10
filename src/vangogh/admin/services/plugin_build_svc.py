"""插件 / Skill 包产物查询服务（只读）。

读 ``static/download/<channel>/plugin-version.json`` 与产物文件，拼出各渠道的当前
版本 / sha256 / 大小 / 下载与安装说明直链。产物由 ``scripts/build_plugin_release.sh``
生成（``server_bootstrap.sh --with-plugins`` 会调用它）。

模块名保留 ``plugin_build``：它读的就是 build 产物。2026-08 撤掉了后台触发构建的
动作（与部署管线重复），只留这条读路径。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from vangogh.admin.schemas import PluginChannelInfo
from vangogh.common.config import get_config

logger = logging.getLogger(__name__)

# static/download 下各渠道的产物布局。名字必须与 scripts/build_plugin_release.sh 的
# case 分支逐字一致：后台只读产物，对不上不会报错、只会永远显示「未构建」，所以改名
# 两边同步（由 tests/unit/test_plugin_channel_layout.py 守着）。
CHANNEL_LAYOUT: dict[str, dict[str, str]] = {
    "claude-code": {
        "channel_dir": "claude-plugin",
        "latest_filename": "vangogh-plugin-latest.tar.gz",
        "install_doc_filename": "INSTALL.md",
    },
    "codex": {
        "channel_dir": "codex-plugin",
        "latest_filename": "vangogh-codex-plugin-latest.tar.gz",
        "install_doc_filename": "CODEX_INSTALL.md",
    },
    "openclaw": {
        "channel_dir": "openclaw-plugin",
        "latest_filename": "vangogh-openclaw-plugin-latest.tar.gz",
        "install_doc_filename": "OPENCLAW_INSTALL.md",
    },
    "skill-vangogh-operate": {
        "channel_dir": "skill-vangogh-operate",
        "latest_filename": "vangogh-operate-skill-latest.tar.gz",
        "install_doc_filename": "SKILL_INSTALL.md",
    },
}

REPO_ROOT = Path(__file__).resolve().parents[4]


def _static_root() -> Path:
    """static_dir 可能是相对路径（默认 "static"），此处相对仓库根解析。

    注意 gateway 侧挂载 /download 时是相对进程 CWD 解析（``gateway/server.py``）。
    生产 systemd 的 WorkingDirectory 就是仓库根，两者一致；若哪天从子目录启动
    admin，这里读的目录会与 gateway 挂的目录分叉。
    """
    raw = get_config().server.static_dir
    p = Path(raw)
    return p if p.is_absolute() else REPO_ROOT / p


def describe_channel(channel: str) -> PluginChannelInfo:
    """读 static/download/<channel>/plugin-version.json + 文件大小，拼下载链接。"""
    layout = CHANNEL_LAYOUT[channel]
    channel_dir = layout["channel_dir"]
    latest_filename = layout["latest_filename"]
    install_doc_filename = layout["install_doc_filename"]
    base = _static_root() / "download" / channel_dir
    version_path = base / "plugin-version.json"
    latest_path = base / latest_filename
    install_doc_path = base / install_doc_filename

    current_version: str | None = None
    built_at: str | None = None
    sha256: str | None = None
    if version_path.exists():
        try:
            meta = json.loads(version_path.read_text(encoding="utf-8"))
            current_version = meta.get("version")
            built_at = meta.get("built_at")
            sha256 = meta.get("sha256")
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("读取 %s 失败：%s", version_path, exc)

    # 每个渠道只 stat 一次：exists() 本身就是一次 stat，且不缓存结果——下面这两个
    # 布尔要被返回值再用一遍，取完就存住。
    size_bytes: int | None = None
    try:
        size_bytes = latest_path.stat().st_size
    except OSError:
        pass
    latest_exists = size_bytes is not None
    doc_exists = install_doc_path.exists()

    gateway_url = get_config().server.gateway_url or ""
    download_url: str | None = None
    install_doc_url: str | None = None
    if gateway_url:
        gateway_url = gateway_url.rstrip("/")
        download_url = f"{gateway_url}/download/{channel_dir}/{latest_filename}"
        if doc_exists:
            install_doc_url = (
                f"{gateway_url}/download/{channel_dir}/{install_doc_filename}"
            )

    return PluginChannelInfo(
        channel=channel,
        channel_dir=channel_dir,
        current_version=current_version,
        built_at=built_at,
        sha256=sha256,
        latest_filename=latest_filename if latest_exists else None,
        size_bytes=size_bytes,
        download_url=download_url,
        install_doc_filename=install_doc_filename if doc_exists else None,
        install_doc_url=install_doc_url,
    )


def list_channels() -> list[PluginChannelInfo]:
    return [describe_channel(ch) for ch in CHANNEL_LAYOUT]
