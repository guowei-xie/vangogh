#!/usr/bin/env python3
"""Print one `<role>\t<version>` line per cache file in $1.

Used by bootstrap.sh / doctor / role-status to avoid N+1 python startups.
Silently skips unreadable or malformed JSON files.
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

if len(sys.argv) < 2:
    sys.exit(0)

cache_dir = sys.argv[1]
for fname in sorted(glob.glob(os.path.join(cache_dir, "*.json"))):
    try:
        d = json.load(open(fname))
        role = d.get("role", "")
        ver = d.get("version", "")
        if role:
            print(f"{role}\t{ver}")
    except Exception:
        continue
