#!/usr/bin/env python3
"""Print one `<role>\t<version>` line per cache file in $1.

Used by bootstrap.sh / doctor to avoid N+1 python startups.
Silently skips unreadable or malformed JSON files.

同时作为模块被 import（``iter_cached_packs`` / ``iter_cached_roles``）：render_mcp_config、
role_skills、commands/ask.py、commands/role_status.py，让「已缓存角色」只有一个定义。
"""
import glob
import json
import os
import sys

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

force_utf8_io()

try:
    from vangogh_ids import valid_id  # type: ignore  # noqa: E402  编号规则唯一出处
except Exception:  # noqa: BLE001
    # 安装损坏、缺 scripts/_shared 时也要能读出本地版本，否则每次启动都把所有角色重拉一遍。
    # 规则与 _shared/vangogh_ids.py 相同。
    import re as _re

    _ID_RE = _re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}\Z")

    def valid_id(value):  # type: ignore[no-redef]
        return isinstance(value, str) and bool(_ID_RE.match(value))


def iter_cached_packs(cache_dir):
    """按文件名排序产出缓存里的角色包（dict）。

    「什么算一个已缓存角色」的唯一定义：bootstrap / doctor / role-status / ask /
    角色技能生成 / 免审清单都走这里，免得缓存布局一变只改到一边。
    坏文件、缺 role 字段、角色编码不合规（会拼进文件名）的文件静默跳过。
    """
    out = []
    for fname in sorted(glob.glob(os.path.join(cache_dir, "*.json"))):
        try:
            with open(fname, encoding="utf-8") as fh:
                d = json.load(fh)
        except Exception:
            continue
        if isinstance(d, dict) and valid_id(d.get("role")):
            out.append(d)
    return out


def iter_cached_roles(cache_dir):
    """``(role, version)`` 列表，见 iter_cached_packs。"""
    return [(d["role"], str(d.get("version") or "")) for d in iter_cached_packs(cache_dir)]


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(0)
    for _role, _ver in iter_cached_roles(sys.argv[1]):
        print(f"{_role}\t{_ver}")
