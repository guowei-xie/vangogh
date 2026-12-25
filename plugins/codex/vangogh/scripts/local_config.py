"""Credential storage shared with vangogh and isolated Codex runtime paths."""

import json
import os
import re
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
HOME = Path(os.environ.get("VANGOGH_HOME") or Path.home() / ".vangogh").expanduser().resolve()
STATE = HOME / "codex"
SOURCE_CLIENT = "codex"
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]+\Z")
WINDOWS = os.name == "nt"
# Windows 上拿不到锁时最多等这么久（会话启动同步最长约 40 秒）；POSIX 的 flock 照旧一直等
LOCK_WAIT_SEC = 120


@contextmanager
def file_lock(path):
    """独占锁住一个专用锁文件（只加锁、不读写内容）。POSIX 用 flock，Windows 用 msvcrt。"""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open("ab") as handle:
        if not WINDOWS:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
            yield
            return
        import msvcrt

        # msvcrt 从当前位置起锁定若干字节；锁文件可以为空，锁住 EOF 之后的字节也合法
        handle.seek(0)
        deadline = time.monotonic() + LOCK_WAIT_SEC
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise OSError(f"等待锁 {path.name} 超时，请确认没有其他 vangogh 命令卡住") from None
                time.sleep(0.1)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def force_utf8_io():
    """Windows 控制台默认 GBK：Codex 按 UTF-8 读 hook 输出，中文必须以 UTF-8 收发。"""
    if not WINDOWS:
        return
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def plugin_command(*args):
    """给模型看的本机插件命令：mac/linux 用 vangogh.sh；Windows 的模型 shell 是 PowerShell，用 vangogh.cmd。"""
    if WINDOWS:
        base = f'& "{ROOT / "scripts" / "vangogh.cmd"}"'
    else:
        base = f'/bin/sh "{ROOT / "scripts/vangogh.sh"}"'
    return " ".join([base, *args])


WINDOWS_USAGE = ("本机是 Windows（PowerShell）：插件命令用 `{command}`。需要从 stdin 提供内容的操作，"
                 "先把内容写进 UTF-8 文件，再在命令里加 `--input-file <文件>`，不要用管道传入（中文会变成问号）。")


def atomic_write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(value)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def read_text(path):
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def gateway_url(override=""):
    release = read_text(ROOT / "_release.json")
    url = (override or read_text(STATE / "gateway") or
           (json.loads(release)["gateway_url"] if release else "")).strip().rstrip("/")
    parts = urlsplit(url)
    local_http = parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
    if not parts.hostname or (parts.scheme != "https" and not local_http):
        raise ValueError("请配置 HTTPS 网关（本地 dev 网关可以用 HTTP）")
    if parts.username or parts.password or parts.query or parts.fragment or any(c.isspace() for c in url):
        raise ValueError("网关地址需为无凭据、查询或锚点的 URL")
    return url


def token():
    secret = read_text(HOME / "token")
    if not TOKEN_PATTERN.fullmatch(secret):
        raise ValueError("token 缺失或格式不正确，请在终端运行 token-set")
    return secret
