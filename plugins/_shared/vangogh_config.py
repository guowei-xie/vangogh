"""客户端本地配置的唯一读取入口：网关地址与 token。

以前「读网关地址」在命令、bootstrap、doctor、sync_pref 里各写了一份，行为已经开始不一致
（有的只认环境变量，于是 /collect、/role-status 在没 source env 的终端里读不到地址）。
所有 Python 脚本都从这里取；shell 脚本用 ``python3 vangogh_config.py gateway-url``。

优先级：显式参数 > 进程环境变量 VANGOGH_GATEWAY_URL > ``$VANGOGH_HOME/env`` 里的字面值。
纯标准库，兼容系统 python3（可能 <3.10，不用新语法）。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def vangogh_home() -> Path:
    home = os.environ.get("VANGOGH_HOME") or os.path.join(os.environ.get("HOME", str(Path.home())), ".vangogh")
    return Path(home)


def normalize_gateway_url(url: str) -> str:
    """与 build_plugin_release.sh 的 normalize 对齐：去空白/尾斜杠、补 scheme。"""
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if "://" not in url:
        url = "http://" + url
    return url


def parse_env_gateway_url(env_path: Path) -> str:
    """从 env 文件里抠出 VANGOGH_GATEWAY_URL 的字面值；含命令替换的行跳过。"""
    try:
        text = env_path.read_text(encoding="utf-8")
    except OSError:
        return ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if not line.startswith("VANGOGH_GATEWAY_URL="):
            continue
        value = line[len("VANGOGH_GATEWAY_URL="):].strip()
        if value and value[0] in ("'", '"') and value[-1] == value[0]:
            value = value[1:-1]
        if "$(" in value or "${" in value:
            continue
        return value
    return ""


def resolve_gateway_url(arg_url: str = "", home: Path | None = None) -> str:
    for candidate in (arg_url, os.environ.get("VANGOGH_GATEWAY_URL", "")):
        norm = normalize_gateway_url(candidate)
        if norm:
            return norm
    return normalize_gateway_url(parse_env_gateway_url((home or vangogh_home()) / "env"))


def read_token(token_file: Path | None = None) -> str:
    path = token_file or (vangogh_home() / "token")
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


if __name__ == "__main__":
    if sys.argv[1:] == ["gateway-url"]:
        url = resolve_gateway_url()
        print(url)
        sys.exit(0 if url else 1)
    print("usage: vangogh_config.py gateway-url", file=sys.stderr)
    sys.exit(2)
