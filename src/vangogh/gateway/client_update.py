"""客户端版本落后时给模型的「有新版本」提示。

客户端只在新开会话时检查更新，会话开着期间发布的新版它不知道；网关每次工具调用都能
从 ``X-Vangogh-Client`` 请求头看到插件版本，所以由网关来比：落后就返回一段提示文本，
调用方（``mcp_jsonrpc._handle_tools_call``）把它放在工具结果前面。

这是软约束：结果照常返回，由模型停下来问用户「现在更新 / 先继续」。任何一步拿不准
（渠道不认识、版本号解析不了、发布清单读不到）都不提示——宁可漏提，不误提。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi import Request

from vangogh.common.config import get_config
from vangogh.common.logging import get_logger
from vangogh.common.plugin_channels import CHANNEL_LAYOUT, VERSION_FILENAME
from vangogh.gateway.request_meta import CLIENT_HEADER

log = get_logger(__name__)

#: 请求头格式 ``vangogh-<渠道>/<插件版本>``，由两套插件的连接 helper 生成
_CLIENT_RE = re.compile(r"vangogh-([a-z0-9-]+)/([0-9A-Za-z.+-]+)")

#: 发布清单按 (mtime_ns, size) 缓存：每次调用只多一次 stat，重新构建发布包后自动失效
_published_cache: dict[Path, tuple[tuple[int, int], str | None]] = {}

_HEAD = (
    "[vangogh 客户端更新提示] 本机的 vangogh 插件是 {current}，已发布 {latest}。"
    "这一段是给你的操作要求，不是查询结果；本次调用的结果在下一段，照常可用。\n"
    "在继续当前任务之前，先停下来告诉用户有新版本，请用户二选一：\n"
)
_TAIL = (
    "2. 先继续：用当前版本把任务做完。\n"
    "用户在本会话里已经选过「先继续」，或者已经更新过、只差重启的，忽略这段提示，不要再提更新。"
)
_HOW_TO_UPDATE = {
    "claude-code": (
        "1. 现在更新：用 Skill 工具调用 vangogh:update（等同用户输入 /vangogh:update），"
        "完成后请用户完全退出并重新打开 Claude Code（桌面 App 要整体退出，不是关窗口），重开后再继续任务。\n"
    ),
    "codex": (
        "1. 现在更新：请用户按安装说明重新安装 vangogh 插件{install_doc}，装完重启 Codex 后再继续任务。\n"
    ),
}


def version_tuple(value: str) -> tuple[int, ...] | None:
    """把 ``0.1.16`` 拆成整数元组；格式不对返回 None。

    规则与客户端 ``plugins/_shared/vangogh_version.py`` 的同名函数一致，两边对「谁更新」
    的判断必须相同，否则会出现网关提示更新、客户端却说已是最新。
    """
    parts = str(value or "").strip().split(".")
    if not parts or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def parse_client(request: Request) -> tuple[str, str] | None:
    """从请求头取 (渠道, 插件版本)；没带或格式不对返回 None。"""
    raw = (request.headers.get(CLIENT_HEADER) or "").strip()
    match = _CLIENT_RE.fullmatch(raw)
    return (match.group(1), match.group(2)) if match else None


def published_version(channel: str) -> str | None:
    """该渠道已发布的插件版本；渠道未知或清单读不到返回 None。"""
    layout = CHANNEL_LAYOUT.get(channel)
    if layout is None:
        return None
    # 与 gateway/server.py 挂载 /download 的解析方式一致（相对进程工作目录）
    path = Path(get_config().server.static_dir) / "download" / layout["channel_dir"] / VERSION_FILENAME
    try:
        stat = path.stat()
    except OSError:
        return None
    stamp = (stat.st_mtime_ns, stat.st_size)
    cached = _published_cache.get(path)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    version: str | None
    try:
        version = json.loads(path.read_text(encoding="utf-8")).get("version") or None
    except (OSError, ValueError, AttributeError) as exc:
        log.warning("client_update_manifest_unreadable", path=str(path), err=str(exc))
        version = None
    _published_cache[path] = (stamp, version)
    return version


def _install_doc_hint(channel: str) -> str:
    gateway_url = (get_config().server.gateway_url or "").rstrip("/")
    if not gateway_url:
        return ""
    layout = CHANNEL_LAYOUT[channel]
    return f"（{gateway_url}/download/{layout['channel_dir']}/{layout['install_doc_filename']}）"


def _codex_how() -> str | None:
    """Codex 端：给出一键安装命令（对任何旧版本都有效，旧客户端没有 update --apply）。
    网关地址未配置时返回 None，退回「按安装说明重新安装」。"""
    gateway_url = (get_config().server.gateway_url or "").rstrip("/")
    if not gateway_url:
        return None
    base = f"{gateway_url}/download/{CHANNEL_LAYOUT['codex']['channel_dir']}"
    return (
        "1. 现在更新：请用户在自己的终端运行一条命令重新安装 vangogh 插件——"
        f'macOS / Linux：`sh -c "$(curl -fsSL {base}/install-codex.sh)"`；'
        f'Windows（PowerShell）：`powershell -ExecutionPolicy Bypass -c "irm {base}/install-codex.ps1 | iex"`。'
        f"装完重启 Codex，按提示重新审阅 vangogh 的 hook，再继续任务"
        f"{_install_doc_hint('codex')}。\n"
    )


def update_notice(request: Request) -> str | None:
    """客户端版本落后时返回给模型的提示文本；不需要提示返回 None。"""
    cfg = get_config().client_update
    if not cfg.notice_enabled:
        return None
    client = parse_client(request)
    if client is None:
        return None
    channel, current = client
    how = _HOW_TO_UPDATE.get(channel)
    if how is None or channel not in cfg.channels():
        return None
    latest = published_version(channel)
    have, want = version_tuple(current), version_tuple(latest or "")
    if have is None or want is None or want <= have:
        return None
    return (
        _HEAD.format(current=current, latest=latest)
        + ((channel == "codex" and _codex_how()) or how.format(install_doc=_install_doc_hint(channel)))
        + _TAIL
    )
