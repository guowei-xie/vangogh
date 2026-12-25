#!/usr/bin/env python3
"""data-collector 偏好追加器：append-only 写 ~/.vangogh/preferences.md。

用法：
    echo "<markdown body>" | append_pref.py "<section_title>"
    echo "渠道分析默认按 source_id" | append_pref.py "常用维度（新增）"
    append_pref.py "<section_title>" --file <暂存目录下的 draft-*.txt>   # 正文带花括号/引号时用，读完即删

规则：
- 文件不存在则创建（优先使用插件包内 `defaults/preferences.md`）
- 用 fcntl.flock 防并发
- 单文件上限 1000 字（与服务端一致；超出退出码 3，提示用户精简）
- 每次追加固定格式：
      <!-- appended by data-collector @ ISO_TS -->
      ## <section_title>
      <body>
"""
from __future__ import annotations

import fcntl
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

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
from sync_pref import DISABLED_NOTE, injectable, prefs_enabled  # type: ignore  # noqa: E402
from sync_pref import PREF_MAX_CHARS as MAX_CHARS  # type: ignore  # noqa: E402

HEADER = "# 我的使用偏好\n"
SOURCE_CLIENT = "claude"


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
    candidates = []
    plugin_root = os.environ.get("CLAUDE_PLUGIN_ROOT") or os.environ.get("VANGOGH_PLUGIN_DIR")
    if plugin_root:
        candidates.append(Path(plugin_root) / "defaults" / "preferences.md")
    candidates.append(Path(__file__).resolve().parents[1] / "defaults" / "preferences.md")

    home = os.environ.get("HOME")
    if home:
        candidates.append(Path(home) / ".vangogh" / "plugin" / "defaults" / "preferences.md")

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

    if not prefs_enabled(_resolve_pref_path().parent):
        # 用户关掉了个人偏好：不记，也别让调用方以为记上了
        print(f"[append_pref] {DISABLED_NOTE}，未记录", file=sys.stderr)
        return 4

    section = argv[1].strip()
    if len(argv) >= 4 and argv[2] == "--file":
        staging = (_resolve_pref_path().parent / ".staging").resolve()
        draft = Path(argv[3]).expanduser().resolve()
        if draft.parent != staging or not draft.name.startswith("draft-"):
            print(f"[append_pref] --file 只认 {staging}/draft-*", file=sys.stderr)
            return 2
        try:
            body = draft.read_text(encoding="utf-8-sig").strip()
        except OSError as exc:
            print(f"[append_pref] 读不到 {draft}：{exc}", file=sys.stderr)
            return 2
        try:
            draft.unlink()
        except OSError:
            pass
    elif len(argv) > 2:
        print("usage: append_pref.py <section_title> [--file <draft>]", file=sys.stderr)
        return 2
    else:
        body = sys.stdin.read().strip()
    if not body:
        print("[append_pref] body empty, skip", file=sys.stderr)
        return 0

    path = _resolve_pref_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    ts = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    block = f"\n<!-- appended by data-collector @ {ts} -->\n## {section}\n{body}\n"

    with open(path, "a+", encoding="utf-8") as fp:
        try:
            os.chmod(path, 0o600)  # 偏好只给本人读写；首次创建时 umask 会给出 644
        except OSError:
            pass
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX)
        try:
            fp.seek(0)
            existing = fp.read()
            fp.seek(0, os.SEEK_END)
            # 新建文件时不把模板里的「- 例：…」示范行带进去：那不是用户的偏好
            seed = "" if existing else (injectable(_default_pref_content()) + "\n").lstrip() or HEADER
            existing = existing or seed

            if len((existing + block).strip()) > MAX_CHARS:
                print(
                    f"[append_pref] preferences.md 追加后会超过 {MAX_CHARS} 字上限，"
                    "请先精简已有内容再追加",
                    file=sys.stderr,
                )
                return 3

            fp.write(seed + block)
            fp.flush()
            os.fsync(fp.fileno())
        finally:
            fcntl.flock(fp.fileno(), fcntl.LOCK_UN)

    print(f"[append_pref] appended to {path} ({len(block)} bytes)")
    _try_push_sync()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
