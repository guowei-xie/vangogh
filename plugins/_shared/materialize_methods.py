#!/usr/bin/env python3
"""把 role pack 的 methods[] 物化为本地 invoker 可执行的文件目录。

每个 role 的 methods 目录形如：

    <methods_dir>/
    ├── run.py                  # plugins/_shared/vangogh_run_method.py 的副本
    ├── <method_id>.py.tpl      # script_example 原文
    ├── <method_id>.json        # {"params_schema": [...], "recommended_deps": "..."}
    └── .manifest.sha256        # 当前 methods[] + run.py 的指纹，命中即整体 skip

CLI 形态：codex bootstrap.sh 调
    python3 materialize_methods.py <cache_dir> <shared_dir>
遍历 cache_dir/*.json，把每个 role 物化到 cache_dir/<role>/methods/。

函数形态：claude-code session-start.sh 把 shared_dir 加进 sys.path 后
    from materialize_methods import materialize_role_methods
按 project 范围的 skill 目录调用。
"""
from __future__ import annotations

import hashlib
import json

# Windows 兼容层（与本模块同目录；sync_pref 等姊妹模块用同款）
try:
    from windows_compat import force_utf8_io  # type: ignore
except Exception:  # noqa: BLE001
    def force_utf8_io() -> None:  # type: ignore[no-redef]
        return
import shutil
import sys
from pathlib import Path


def materialize_role_methods(
    methods_dir: Path,
    pack_methods: list[dict] | None,
    run_py_src: Path,
) -> bool:
    """物化单个 role 的 methods/。返回 True=做了写入，False=指纹命中跳过。

    pack_methods 为空列表 / None 时清空目录里残留脚本与 fingerprint，
    保留目录壳。
    """
    pack_methods = pack_methods or []
    methods_dir.mkdir(parents=True, exist_ok=True)
    fingerprint_path = methods_dir / ".manifest.sha256"

    if not pack_methods:
        _prune_orphans(methods_dir, valid_ids=set())
        fingerprint_path.unlink(missing_ok=True)
        return False

    fingerprint = _fingerprint(pack_methods, run_py_src)
    try:
        if fingerprint_path.read_text(encoding="utf-8").strip() == fingerprint:
            return False
    except FileNotFoundError:
        pass

    valid_ids: set[str] = set()
    for m in pack_methods:
        mid = m.get("id")
        script = m.get("script") or ""
        if not mid or not script.strip():
            continue
        valid_ids.add(mid)
        (methods_dir / f"{mid}.py.tpl").write_text(script, encoding="utf-8")
        schema_payload = {
            "params_schema": m.get("params_schema") or [],
            "recommended_deps": m.get("recommended_deps") or "",
            "name": m.get("name") or mid,
        }
        (methods_dir / f"{mid}.json").write_text(
            json.dumps(schema_payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    _prune_orphans(methods_dir, valid_ids)

    if run_py_src.is_file():
        shutil.copyfile(run_py_src, methods_dir / "run.py")

    fingerprint_path.write_text(fingerprint, encoding="utf-8")
    return True


def _fingerprint(pack_methods: list[dict], run_py_src: Path) -> str:
    h = hashlib.sha256()
    h.update(
        json.dumps(pack_methods, sort_keys=True, ensure_ascii=False).encode("utf-8")
    )
    # run.py 升级也算指纹变化——避免老 invoker 残留在新方法旁
    if run_py_src.is_file():
        h.update(b"|run.py:")
        h.update(run_py_src.read_bytes())
    return h.hexdigest()


def _prune_orphans(methods_dir: Path, valid_ids: set[str]) -> None:
    for path in methods_dir.glob("*.py.tpl"):
        stem = path.name[: -len(".py.tpl")]
        if stem not in valid_ids:
            path.unlink()
    for path in methods_dir.glob("*.json"):
        if path.stem not in valid_ids:
            path.unlink()


def main(argv: list[str] | None = None) -> int:
    force_utf8_io()
    argv = argv if argv is not None else sys.argv[1:]
    if len(argv) < 2:
        sys.stderr.write("usage: materialize_methods.py <cache_dir> <shared_dir>\n")
        return 64
    cache_dir = Path(argv[0])
    shared_dir = Path(argv[1])
    run_py_src = shared_dir / "vangogh_run_method.py"
    if not cache_dir.is_dir():
        return 0
    for pack_file in sorted(cache_dir.glob("*.json")):
        try:
            pack = json.loads(pack_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        role = pack.get("role")
        if not role:
            continue
        materialize_role_methods(
            cache_dir / role / "methods",
            pack.get("methods"),
            run_py_src,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
