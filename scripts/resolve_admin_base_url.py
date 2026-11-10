#!/usr/bin/env python3
"""解析写进安装文档的对外 admin REST 基址（`<admin_base_url>` 占位符的值）。

为什么单独成文件（build_plugin_release.sh 里其它 helper 都是内嵌 heredoc）：这段逻辑
出过一次真实事故，需要回归测试盯住。原实现用 `parser.read([config.ini, config.dev.ini])`
一次性读两个候选——**configparser 是后读的覆盖先读的**，于是生产机上（两份配置并存）
dev 的 `http://127.0.0.1:8090` 盖掉了 config.ini 里正确的对外地址，运营 skill 的
SKILL_INSTALL.md 就带着一个运营根本连不上的 admin 地址发了出去，而文档自己下一行还写着
「不要改成 127.0.0.1:8090」。

正确语义与 `resolve_gateway_url` 保持一致：**逐候选、先命中先返回**，而不是合并。

优先级：
  1. `VANGOGH_RELEASE_ADMIN_BASE_URL`（发布时临时覆盖）
  2. 候选配置里第一个有值的 `[lark_notify] admin_base_url`
  3. 发布网关主机 + `[admin] port`（仅适用无反代直连的拓扑）

候选配置：`VANGOGH_CONFIG` 指定的单个文件；否则依次
`deploy/config/config.ini` → `deploy/config/config.dev.ini`。

用法：resolve_admin_base_url.py <已解析的网关地址> <仓库根目录>
"""
from __future__ import annotations

import configparser
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}


def normalize(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if url and "://" not in url:
        url = "http://" + url
    return url


def candidate_configs(repo_root: Path) -> list[Path]:
    env_config = os.environ.get("VANGOGH_CONFIG")
    if env_config:
        return [Path(env_config)]
    return [
        repo_root / "deploy/config/config.ini",
        repo_root / "deploy/config/config.dev.ini",
    ]


def is_loopback(url: str) -> bool:
    return (urlsplit(url).hostname or "") in LOOPBACK_HOSTS


def resolve(gateway_url: str, repo_root: Path) -> str:
    override = normalize(os.environ.get("VANGOGH_RELEASE_ADMIN_BASE_URL", ""))
    if override:
        return override

    admin_port = "8090"
    port_found = False
    for path in candidate_configs(repo_root):
        if not path.exists():
            continue
        parser = configparser.ConfigParser()
        parser.read(path, encoding="utf-8")
        configured = normalize(parser.get("lark_notify", "admin_base_url", fallback=""))
        if configured:
            return configured
        if not port_found:
            value = parser.get("admin", "port", fallback="").strip()
            if value:
                admin_port, port_found = value, True

    parts = urlsplit(normalize(gateway_url))
    host = parts.hostname or "127.0.0.1"
    return urlunsplit((parts.scheme or "http", f"{host}:{admin_port}", "", "", ""))


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print("用法：resolve_admin_base_url.py <网关地址> <仓库根目录>", file=sys.stderr)
        return 2
    gateway_url = normalize(argv[1])
    admin_base_url = resolve(gateway_url, Path(argv[2]))

    # 最后一道保险：网关是对外地址、admin 却解析成 loopback，必然是配置漏了。
    # 与其发出一份运营连不上的安装文档，不如让发布当场失败。
    if admin_base_url and gateway_url and is_loopback(admin_base_url) and not is_loopback(gateway_url):
        print(
            f"[lint] 网关是对外地址（{gateway_url}）但 admin 基址解析成了本机回环"
            f"（{admin_base_url}）——安装文档会写出运营连不上的地址。\n"
            "       请在发布用配置的 [lark_notify] 里设置对外 admin_base_url，"
            "或临时导出 VANGOGH_RELEASE_ADMIN_BASE_URL=https://your-admin 再重试。",
            file=sys.stderr,
        )
        return 1

    print(admin_base_url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
