"""vangogh Codex 插件：下载、校验、解压并安装发布包（首装与更新共用）。

两种用法：
- 一键安装：install-codex.sh / install-codex.ps1 从网关下载本文件后运行
      python codex_setup.py [--gateway <网关地址>] [--no-token]
- 更新：已装插件里运行 `插件命令 update --apply`，由 vangogh_codex.py 调 fetch_and_install。

只用标准库、不引用同目录模块：一键安装时本文件是单独下载下来运行的。
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

# 构建时由 build_plugin_release.sh 替换成发布网关；源码树里保持占位，必须用 --gateway 指定
DEFAULT_GATEWAY = "<gateway_url>"
DOWNLOAD = "download/codex-plugin"
PACKAGE = "vangogh-codex-plugin-latest.tar.gz"
TOKEN = re.compile(r"[A-Za-z0-9_-]+\Z")
TIMEOUT = 60


def say(message):
    print(f"[vangogh] {message}", flush=True)


def check_gateway(url):
    url = (url or "").strip().rstrip("/")
    parts = urlsplit(url)
    local_http = parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
    if "<" in url or not parts.hostname or (parts.scheme != "https" and not local_http):
        raise ValueError("网关地址未确定或不是 HTTPS，请用 --gateway <https 地址> 指定")
    return url


def fetch(url):
    request = Request(url, headers={"User-Agent": "vangogh-codex-setup"})
    with urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310 - 地址已限定 https / 本机 http
        return response.read()


def safe_extract(archive, target):
    """只解出普通文件和目录：拒绝绝对路径、`..`、链接和设备文件，防止包里的条目写到目录外。"""
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        for member in members:
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts or not (member.isfile() or member.isdir()):
                raise ValueError(f"安装包里有不安全的条目：{member.name}")
        if hasattr(tarfile, "data_filter"):
            tar.extractall(target, members=members, filter="data")
        else:  # Python 3.9–3.11 早期版本没有 filter；上面已逐条检查
            tar.extractall(target, members=members)  # noqa: S202


def vangogh_home():
    return Path(os.environ.get("VANGOGH_HOME") or Path.home() / ".vangogh").expanduser()


def has_token():
    try:
        value = (vangogh_home() / "token").read_text(encoding="utf-8-sig").strip()
    except OSError:
        return False
    return bool(TOKEN.fullmatch(value))


def fetch_and_install(gateway, *, token_prompt=True):
    gateway = check_gateway(gateway)
    say(f"从 {gateway} 下载 Codex 插件……")
    meta = json.loads(fetch(f"{gateway}/{DOWNLOAD}/plugin-version.json").decode("utf-8"))
    package = fetch(f"{gateway}/{DOWNLOAD}/{PACKAGE}")
    if hashlib.sha256(package).hexdigest() != str(meta.get("sha256", "")).lower():
        raise ValueError("安装包 SHA-256 与 plugin-version.json 不一致，已停止。请稍后重试")
    say(f"安装包 {meta.get('version', '?')} 校验通过。")
    work = Path(tempfile.mkdtemp(prefix="vangogh-codex-"))
    try:
        archive = work / PACKAGE
        archive.write_bytes(package)
        safe_extract(archive, work)
        root = work / "vangogh"
        entry = root / "scripts" / "vangogh_codex.py"
        if not (root / ".codex-plugin" / "plugin.json").is_file() or not entry.is_file():
            raise ValueError("安装包结构不完整，已停止")
        # 安装器自己加锁、复制插件到私有 marketplace，并记录本解释器供 hook 与鉴权 helper 使用
        subprocess.run([sys.executable, str(entry), "install", gateway], check=True)
        if has_token():
            say("已有 token，沿用。")
        elif token_prompt and sys.stdin.isatty():
            say("请输入 vangogh token（输入时不显示）。")
            subprocess.run([sys.executable, str(entry), "token-set"], check=True)
        else:
            say("还没有配置 token：在终端运行插件命令 token-set 隐藏输入；"
                "由 Codex 代装时，用插件命令 token-set --stdin 从标准输入传入。")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    say("完成。请重启 Codex，在 /hooks（桌面版在设置里）审阅并信任 vangogh 的 hook，再用 vangogh-doctor 自检。")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="codex_setup", description="安装或更新 vangogh Codex 插件")
    parser.add_argument("--gateway", default=os.environ.get("VANGOGH_GATEWAY_URL") or DEFAULT_GATEWAY)
    parser.add_argument("--no-token", action="store_true", help="不提示输入 token")
    opts = parser.parse_args(argv)
    try:
        return fetch_and_install(opts.gateway, token_prompt=not opts.no_token)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        say(f"安装未完成：{error}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
