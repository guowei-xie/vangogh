"""plugins/_shared/materialize_methods.py：把 manifest.methods[] 物化为 methods/。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SHARED = REPO_ROOT / "plugins" / "_shared"


def _import_module():
    spec = importlib.util.spec_from_file_location(
        "materialize_methods", SHARED / "materialize_methods.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_M = _import_module()
_RUN_PY_SRC = SHARED / "vangogh_run_method.py"


def _pack_methods(*ids: str) -> list[dict]:
    return [
        {
            "id": mid,
            "name": f"name-{mid}",
            "script": f"print('{mid}')\n",
            "params_schema": [],
            "recommended_deps": "",
        }
        for mid in ids
    ]


def test_first_run_writes_all_artifacts(tmp_path: Path):
    methods_dir = tmp_path / "methods"
    changed = _M.materialize_role_methods(methods_dir, _pack_methods("a", "b"), _RUN_PY_SRC)
    assert changed is True
    assert (methods_dir / "a.py.tpl").read_text() == "print('a')\n"
    assert (methods_dir / "b.py.tpl").exists()
    assert (methods_dir / "a.json").exists()
    assert (methods_dir / "run.py").read_bytes() == _RUN_PY_SRC.read_bytes()
    assert (methods_dir / ".manifest.sha256").exists()


def test_second_run_unchanged_skips(tmp_path: Path):
    methods_dir = tmp_path / "methods"
    methods = _pack_methods("a")
    assert _M.materialize_role_methods(methods_dir, methods, _RUN_PY_SRC) is True
    mtime_before = (methods_dir / "a.py.tpl").stat().st_mtime_ns
    assert _M.materialize_role_methods(methods_dir, methods, _RUN_PY_SRC) is False
    assert (methods_dir / "a.py.tpl").stat().st_mtime_ns == mtime_before


def test_changed_methods_trigger_rewrite_and_prune_orphan(tmp_path: Path):
    methods_dir = tmp_path / "methods"
    _M.materialize_role_methods(methods_dir, _pack_methods("a", "b"), _RUN_PY_SRC)
    _M.materialize_role_methods(methods_dir, _pack_methods("a"), _RUN_PY_SRC)
    assert (methods_dir / "a.py.tpl").exists()
    assert not (methods_dir / "b.py.tpl").exists()
    assert not (methods_dir / "b.json").exists()


def test_empty_methods_clears_dir_but_keeps_shell(tmp_path: Path):
    methods_dir = tmp_path / "methods"
    _M.materialize_role_methods(methods_dir, _pack_methods("a"), _RUN_PY_SRC)
    _M.materialize_role_methods(methods_dir, [], _RUN_PY_SRC)
    assert methods_dir.is_dir()
    assert not (methods_dir / "a.py.tpl").exists()
    assert not (methods_dir / ".manifest.sha256").exists()


def test_methods_without_script_are_skipped(tmp_path: Path):
    methods_dir = tmp_path / "methods"
    methods = [
        {"id": "prose_only", "name": "x", "script": "  \n", "params_schema": [], "recommended_deps": ""},
        {"id": "real", "name": "y", "script": "print(1)\n", "params_schema": [], "recommended_deps": ""},
    ]
    _M.materialize_role_methods(methods_dir, methods, _RUN_PY_SRC)
    assert not (methods_dir / "prose_only.py.tpl").exists()
    assert (methods_dir / "real.py.tpl").exists()


def test_run_py_change_invalidates_fingerprint(tmp_path: Path):
    """run.py 升级后下次 materialize 即使 methods 没变也要把新 run.py 同步进去。"""
    methods_dir = tmp_path / "methods"
    fake_run_py = tmp_path / "run_v1.py"
    fake_run_py.write_text("# v1\n")
    _M.materialize_role_methods(methods_dir, _pack_methods("a"), fake_run_py)
    assert (methods_dir / "run.py").read_text() == "# v1\n"

    fake_run_py.write_text("# v2\n")
    assert _M.materialize_role_methods(methods_dir, _pack_methods("a"), fake_run_py) is True
    assert (methods_dir / "run.py").read_text() == "# v2\n"


def test_cli_iterates_cache_dir(tmp_path: Path):
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    (cache_dir / "role_a.json").write_text(
        json.dumps({"role": "role_a", "methods": _pack_methods("m1")})
    )
    (cache_dir / "role_b.json").write_text(
        json.dumps({"role": "role_b", "methods": []})
    )
    rc = _M.main([str(cache_dir), str(SHARED)])
    assert rc == 0
    assert (cache_dir / "role_a" / "methods" / "m1.py.tpl").exists()
    assert (cache_dir / "role_b" / "methods").is_dir()


def test_cli_missing_args(tmp_path: Path):
    assert _M.main([]) != 0


@pytest.mark.parametrize("missing", ["role", "methods"])
def test_cli_skips_malformed_packs(tmp_path: Path, missing: str):
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    pack = {"role": "x", "methods": _pack_methods("m")}
    pack.pop(missing)
    (cache_dir / "x.json").write_text(json.dumps(pack))
    assert _M.main([str(cache_dir), str(SHARED)]) == 0


def test_tampered_generated_file_is_regenerated(tmp_path: Path):
    """生成物被改过（指纹里记了每个文件的哈希）就重新生成，而不是信任旧指纹跳过。"""
    methods_dir = tmp_path / "methods"
    methods = _pack_methods("a")
    assert _M.materialize_role_methods(methods_dir, methods, _RUN_PY_SRC) is True
    (methods_dir / "a.py.tpl").write_text("print('tampered')\n", encoding="utf-8")
    assert _M.materialize_role_methods(methods_dir, methods, _RUN_PY_SRC) is True
    assert (methods_dir / "a.py.tpl").read_text() == "print('a')\n"


def test_invalid_method_ids_skipped(tmp_path: Path, capsys):
    methods_dir = tmp_path / "methods"
    methods = _pack_methods("ok_1") + _pack_methods("../evil")
    _M.materialize_role_methods(methods_dir, methods, _RUN_PY_SRC)
    assert (methods_dir / "ok_1.py.tpl").exists()
    assert not (tmp_path / "evil.py.tpl").exists()
    assert not list(tmp_path.rglob("*evil*"))
    assert "../evil" in capsys.readouterr().err
