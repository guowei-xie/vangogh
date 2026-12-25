"""插件版本与 User-Agent 的唯一出处。

以前各脚本的 User-Agent 都是写死的假版本（``vangogh-claude-client/0.2``、
``vangogh-doctor/0.1.x`` 等），网关审计里看不出用户到底跑的哪一版客户端。现在一律从插件
描述文件读真实版本。

描述文件的位置：Claude Code 版以 ``.claude-plugin/plugin.json`` 为准（官方约定位置）；
发布包另在根目录放一份同内容的 ``plugin.json``，只为让旧版自更新器能校验、能读到版本。
Codex 版是 ``.codex-plugin/plugin.json``。

用法：
- Python：``from vangogh_version import user_agent``；``user_agent("claude-client")``
- shell：``python3 vangogh_version.py user-agent doctor``，或 ``python3 vangogh_version.py version``

纯标准库，兼容系统 python3（可能 <3.10）。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

MANIFEST_CANDIDATES = (
    ".claude-plugin/plugin.json",
    "plugin.json",
    ".codex-plugin/plugin.json",
)


def manifest_path(plugin_dir: Path) -> Path | None:
    """插件描述文件路径；新位置优先，找不到返回 None。"""
    for rel in MANIFEST_CANDIDATES:
        path = plugin_dir / rel
        if path.is_file():
            return path
    return None


def plugin_version(plugin_dir: Path | None = None) -> str:
    """读插件版本；读不到返回空串。plugin_dir 缺省按本文件位置推断。"""
    for base in ([plugin_dir] if plugin_dir else _default_plugin_dirs()):
        path = manifest_path(base)
        if path is None:
            continue
        try:
            return str(json.loads(path.read_text(encoding="utf-8-sig")).get("version") or "")
        except (OSError, ValueError, AttributeError):
            return ""
    return ""


def version_tuple(value: str) -> tuple[int, ...] | None:
    """把 ``0.1.16`` 这样的版本号拆成整数元组；格式不对返回 None（调用方据此不做比较）。"""
    parts = str(value or "").strip().split(".")
    if not parts or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def is_newer(candidate: str, current: str) -> bool | None:
    """candidate 是否比 current 新；任一版本号无法解析时返回 None。"""
    a, b = version_tuple(candidate), version_tuple(current)
    if a is None or b is None:
        return None
    return a > b


def _default_plugin_dirs() -> list[Path]:
    """发布包里本文件在 ``<plugin>/scripts/_shared/``；源码树里在 ``plugins/_shared/``，
    那时只能靠 CLAUDE_PLUGIN_ROOT 知道是哪个插件。"""
    out: list[Path] = []
    root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if root:
        out.append(Path(root))
    here = Path(__file__).resolve().parent
    if here.parent.name == "scripts":
        out.append(here.parent.parent)
    return out


def user_agent(channel: str, plugin_dir: Path | None = None) -> str:
    """形如 ``vangogh-claude-client/<插件版本>``；版本读不到时写 ``dev``。"""
    return f"vangogh-{channel}/{plugin_version(plugin_dir) or 'dev'}"


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["version"]:
        print(plugin_version(Path(args[1]) if len(args) > 1 else None))
        sys.exit(0)
    if args[:1] == ["user-agent"] and len(args) >= 2:
        print(user_agent(args[1], Path(args[2]) if len(args) > 2 else None))
        sys.exit(0)
    print("usage: vangogh_version.py version [plugin_dir] | user-agent <channel> [plugin_dir]", file=sys.stderr)
    sys.exit(2)
