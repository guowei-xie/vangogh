"""客户端发布渠道在 ``static/download`` 下的产物布局。

运营后台（发放页读产物）和网关（比对客户端版本）共用这一份。名字必须与
``scripts/build_plugin_release.sh`` 的 case 分支逐字一致：两边都只读产物，对不上不会
报错、只会永远显示「未构建」或永远不提示更新，所以改名三处同步（由
``tests/unit/test_plugin_channel_layout.py`` 守着）。
"""
from __future__ import annotations

#: 各渠道发布清单的文件名，内容是 ``{"version", "built_at", "sha256"}``
VERSION_FILENAME = "plugin-version.json"

CHANNEL_LAYOUT: dict[str, dict[str, str]] = {
    "claude-code": {
        "channel_dir": "claude-plugin",
        "latest_filename": "vangogh-plugin-latest.tar.gz",
        "install_doc_filename": "INSTALL.md",
    },
    # Codex（2026-12-03 恢复）：build_plugin_release.sh all 已包含它，也可单独跑 codex。
    "codex": {
        "channel_dir": "codex-plugin",
        "latest_filename": "vangogh-codex-plugin-latest.tar.gz",
        "install_doc_filename": "INSTALL.md",
    },
    "skill-vangogh-operate": {
        "channel_dir": "skill-vangogh-operate",
        "latest_filename": "vangogh-operate-skill-latest.tar.gz",
        "install_doc_filename": "SKILL_INSTALL.md",
    },
}
