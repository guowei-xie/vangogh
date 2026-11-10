#!/usr/bin/env python3
"""Print one `<role>\t<version>` line per cache file in $1.

Used by bootstrap.sh / doctor / role-status to avoid N+1 python startups.
Silently skips unreadable or malformed JSON files.

同时作为模块被 render_mcp_config.py import（``iter_cached_roles``），
让「已缓存角色」在 CLI 与免审清单之间只有一个定义。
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

def iter_cached_roles(cache_dir):
    """按 role code 排序产出 ``(role, version)``。

    「什么算一个已缓存角色」的唯一定义。CLI（bootstrap / doctor / role-status）与
    render_mcp_config 的免审清单条目都走这里，免得缓存布局一变只改到一边。
    坏文件、缺 role 字段的文件静默跳过——枚举不该因为一个残缺缓存整体失败。
    """
    out = []
    for fname in sorted(glob.glob(os.path.join(cache_dir, "*.json"))):
        try:
            d = json.load(open(fname))
            role = d.get("role", "")
            ver = d.get("version", "")
        except Exception:
            continue
        if role:
            out.append((role, ver))
    return out


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(0)
    for _role, _ver in iter_cached_roles(sys.argv[1]):
        print(f"{_role}\t{_ver}")
