#!/usr/bin/env python3
"""data-collector 偏好追加器：append-only 写 ~/.vangogh/preferences.md。

用法：
    echo "<markdown body>" | append_pref.py "<section_title>"
    echo "渠道分析默认按 source_id" | append_pref.py "常用维度（新增）"

规则：
- 文件不存在则创建（优先使用插件包内 `defaults/preferences.md`）
- 用 fcntl.flock 防并发（Windows 没有 fcntl：由调用方 vangogh_codex.py pref append 持有的 .sync_pref.lock 防并发）
- 单文件上限 1000 字（与服务端一致；超出退出码 3，提示用户精简）
- 每次追加固定格式：
      <!-- appended by data-collector @ ISO_TS -->
      ## <section_title>
      <body>
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from local_config import SOURCE_CLIENT

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

# Windows 兼容层（UTF-8 I/O + BOM 容忍）
_HERE = __import__("pathlib").Path(__file__).resolve().parent
for _shared in (
    _HERE / "_shared",
    _HERE.parent.parent.parent.parent / "plugins" / "_shared",
):
    if (_shared / "windows_compat.py").is_file():
        __import__("sys").path.insert(0, str(_shared))
        break
try:
    from windows_compat import force_utf8_io  # type: ignore
except Exception:  # noqa: BLE001
    def force_utf8_io() -> None:  # type: ignore[no-redef]
        return

# 上限唯一出处（客户端侧）在 sync_pref
from sync_pref import PREF_MAX_CHARS as MAX_CHARS  # type: ignore  # noqa: E402

HEADER = "# preferences.md\n\n"


def _try_push_sync() -> None:
    """append 成功后异步推一次远端；失败不阻塞、不抛错。

    sync_pref.py 自己处理 sync_enabled=false / 网络不通 / 冲突。
    """
    here = Path(__file__).resolve().parent
    candidates = (
        here / "_shared" / "sync_pref.py",
        here.parent.parent.parent.parent / "plugins" / "_shared" / "sync_pref.py",
    )
    for script in candidates:
        if script.is_file():
            env = os.environ.copy()
            env.setdefault("VANGOGH_SOURCE_CLIENT", SOURCE_CLIENT)
            try:
                subprocess.Popen(  # noqa: S603 - 受控脚本路径
                    [sys.executable, str(script), "push"],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except OSError:
                pass
            return


def _resolve_pref_path() -> Path:
    home = os.environ.get("VANGOGH_HOME") or os.path.join(
        os.environ.get("HOME", str(Path.home())), ".vangogh"
    )
    return Path(home) / "preferences.md"


def _default_pref_content() -> str:
    candidates = (Path(__file__).resolve().parents[1] / "defaults" / "preferences.md",)

    for path in candidates:
        try:
            if path.is_file():
                return path.read_text(encoding="utf-8").rstrip() + "\n"
        except OSError:
            continue
    return HEADER


def main(argv: list[str]) -> int:
    force_utf8_io()
    if len(argv) < 2 or not argv[1].strip():
        print("usage: append_pref.py <section_title>", file=sys.stderr)
        return 2

    section = argv[1].strip()
    body = sys.stdin.read().strip()
    if not body:
        print("[append_pref] body empty, skip", file=sys.stderr)
        return 0

    path = _resolve_pref_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    ts = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")  # noqa: UP017 - Python 3.9
    block = f"\n<!-- appended by data-collector @ {ts} -->\n## {section}\n{body}\n"

    with open(path, "a+", encoding="utf-8") as fp:
        if fcntl is not None:
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX)
        try:
            fp.seek(0)
            existing = fp.read()
            fp.seek(0, os.SEEK_END)
            if not existing:
                existing = _default_pref_content()
                fp.write(existing)

            if len((existing + block).strip()) > MAX_CHARS:
                print(
                    f"[append_pref] preferences.md 追加后会超过 {MAX_CHARS} 字上限，"
                    "请先精简已有内容再追加",
                    file=sys.stderr,
                )
                return 3

            fp.write(block)
            fp.flush()
            os.fsync(fp.fileno())
        finally:
            if fcntl is not None:
                fcntl.flock(fp.fileno(), fcntl.LOCK_UN)

    print(f"[append_pref] appended to {path} ({len(block)} bytes)")
    _try_push_sync()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
