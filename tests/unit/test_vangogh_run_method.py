"""plugins/_shared/vangogh_run_method.py：role-pack 下发的方法脚本本地 invoker。

通过 subprocess 直接调用，模拟 bootstrap 落盘后的 methods/ 目录结构。
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
INVOKER = REPO_ROOT / "plugins" / "_shared" / "vangogh_run_method.py"


def _import_invoker_module():
    spec = importlib.util.spec_from_file_location("vangogh_run_method", INVOKER)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_INVOKER = _import_invoker_module()


def _run(
    methods_dir: Path,
    method_id: str,
    params: dict,
    *,
    tmp_home: Path,
) -> subprocess.CompletedProcess:
    runner = methods_dir / "run.py"
    runner.write_text(INVOKER.read_text(encoding="utf-8"), encoding="utf-8")
    env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "VANGOGH_HOME": str(tmp_home),
    }
    return subprocess.run(
        [sys.executable, str(runner), method_id, json.dumps(params, ensure_ascii=False)],
        capture_output=True,
        text=True,
        env=env,
    )


def _write_method(
    methods_dir: Path, method_id: str, script: str, params_schema: list[dict]
) -> None:
    (methods_dir / f"{method_id}.py.tpl").write_text(script, encoding="utf-8")
    (methods_dir / f"{method_id}.json").write_text(
        json.dumps({"params_schema": params_schema, "recommended_deps": "", "name": method_id}),
        encoding="utf-8",
    )


def _first_line(stderr: str) -> str:
    return stderr.splitlines()[0] if stderr else ""


@pytest.fixture
def methods_dir(tmp_path: Path) -> Path:
    d = tmp_path / "methods"
    d.mkdir()
    return d


def test_happy_path_injects_params_dict(tmp_path: Path, methods_dir: Path):
    _write_method(
        methods_dir,
        "echo",
        "print(params['term'].upper())\n",
        [{"name": "term", "type": "string", "required": True}],
    )
    proc = _run(methods_dir, "echo", {"term": "2026春"}, tmp_home=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "2026春".upper()


def test_missing_required_param_reports_error(tmp_path: Path, methods_dir: Path):
    _write_method(
        methods_dir,
        "echo",
        "print(params['term'])\n",
        [{"name": "term", "type": "string", "required": True}],
    )
    proc = _run(methods_dir, "echo", {}, tmp_home=tmp_path)
    assert proc.returncode != 0
    assert _first_line(proc.stderr) == f"VANGOGH_METHOD_ERROR echo {_INVOKER.ERR_PARAMS_MISSING}"


def test_unknown_param_is_rejected(tmp_path: Path, methods_dir: Path):
    _write_method(
        methods_dir,
        "echo",
        "print('ok')\n",
        [{"name": "term", "type": "string"}],
    )
    proc = _run(methods_dir, "echo", {"foo": 1}, tmp_home=tmp_path)
    assert proc.returncode != 0
    assert _first_line(proc.stderr) == f"VANGOGH_METHOD_ERROR echo {_INVOKER.ERR_PARAMS_UNKNOWN}"


def test_type_check_blocks_wrong_type(tmp_path: Path, methods_dir: Path):
    _write_method(
        methods_dir,
        "echo",
        "print(params['n'] + 1)\n",
        [{"name": "n", "type": "int", "required": True}],
    )
    proc = _run(methods_dir, "echo", {"n": "not-a-number"}, tmp_home=tmp_path)
    assert proc.returncode != 0
    assert _first_line(proc.stderr) == f"VANGOGH_METHOD_ERROR echo {_INVOKER.ERR_PARAMS_TYPE}"


def test_missing_template_reports_error(tmp_path: Path, methods_dir: Path):
    proc = _run(methods_dir, "ghost", {}, tmp_home=tmp_path)
    assert proc.returncode != 0
    assert f"VANGOGH_METHOD_ERROR ghost {_INVOKER.ERR_SCHEMA_MISSING}" in proc.stderr


def test_int_param_rejects_bool(tmp_path: Path, methods_dir: Path):
    """bool 是 int 子类，但 schema 要 int 时应排除 bool，避免 True 当 1。"""
    _write_method(
        methods_dir,
        "echo",
        "print(params['n'])\n",
        [{"name": "n", "type": "int", "required": True}],
    )
    proc = _run(methods_dir, "echo", {"n": True}, tmp_home=tmp_path)
    assert proc.returncode != 0
    assert _INVOKER.ERR_PARAMS_TYPE in proc.stderr


def test_script_failure_propagates_exit_code(tmp_path: Path, methods_dir: Path):
    _write_method(
        methods_dir,
        "boom",
        "raise SystemExit(7)\n",
        [],
    )
    proc = _run(methods_dir, "boom", {}, tmp_home=tmp_path)
    assert proc.returncode == 7


@pytest.mark.parametrize("bad", ["../escape", "a/b", ".hidden", ""])
def test_method_id_with_path_chars_rejected(tmp_path: Path, methods_dir: Path, bad: str):
    """方法编号会拼进文件名：带路径字符的直接拒绝，不去碰 methods/ 以外的文件。"""
    (tmp_path / "escape.py.tpl").write_text("print('pwned')\n", encoding="utf-8")
    proc = _run(methods_dir, bad, {}, tmp_home=tmp_path)
    assert proc.returncode == 64
    assert " METHOD_ID" in proc.stderr
    assert "pwned" not in proc.stdout


def test_script_timeout_is_reported(tmp_path: Path, methods_dir: Path):
    _write_method(methods_dir, "slow", "import time\ntime.sleep(30)\n", [])
    runner = methods_dir / "run.py"
    runner.write_text(INVOKER.read_text(encoding="utf-8"), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(runner), "slow", "{}"], capture_output=True, text=True,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "VANGOGH_HOME": str(tmp_path), "VANGOGH_METHOD_TIMEOUT": "1"},
        timeout=20,
    )
    assert proc.returncode != 0
    assert " TIMEOUT" in proc.stderr


def test_missing_dependency_gets_install_hint(tmp_path: Path, methods_dir: Path):
    """用户的 python3 没装分析库时，光有 ModuleNotFoundError 堆栈不知道怎么办：补一行安装提示。"""
    _write_method(methods_dir, "needs_lib", "import vangogh_no_such_lib_xyz\n", [])
    (methods_dir / "needs_lib.json").write_text(json.dumps({
        "params_schema": [], "recommended_deps": "json, vangogh-no-such-lib-xyz>=1.0", "name": "x"}), encoding="utf-8")
    proc = _run(methods_dir, "needs_lib", {}, tmp_home=tmp_path)
    assert proc.returncode != 0
    # 契约：错误行是 stderr 首行，堆栈跟在后面；安装命令保留版本约束
    assert proc.stderr.startswith("VANGOGH_METHOD_ERROR needs_lib DEPS_MISSING")
    assert "ModuleNotFoundError" in proc.stderr
    assert '-m pip install "vangogh-no-such-lib-xyz>=1.0"' in proc.stderr and "pip install json" not in proc.stderr


def test_script_stderr_still_reaches_caller_on_success(tmp_path: Path, methods_dir: Path):
    _write_method(methods_dir, "warns", "import sys\nsys.stderr.write('提示：样本偏少\\n')\nprint('ok')\n", [])
    proc = _run(methods_dir, "warns", {}, tmp_home=tmp_path)
    assert proc.returncode == 0 and "提示：样本偏少" in proc.stderr and "ok" in proc.stdout


def test_failure_with_all_deps_present_adds_no_hint(tmp_path: Path, methods_dir: Path):
    _write_method(methods_dir, "boom", "raise SystemExit(3)\n", [])
    (methods_dir / "boom.json").write_text(json.dumps({
        "params_schema": [], "recommended_deps": ["json", "os"], "name": "x"}), encoding="utf-8")
    proc = _run(methods_dir, "boom", {}, tmp_home=tmp_path)
    assert proc.returncode == 3 and "DEPS_MISSING" not in proc.stderr
