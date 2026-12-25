"""/vangogh:ask 的可达性探测与 /vangogh:role-status 在网关慢、网关挂时的提示。"""
from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
COMMANDS = REPO_ROOT / "plugins" / "claude-code" / "vangogh" / "scripts" / "commands"
SHARED = REPO_ROOT / "plugins" / "_shared"


def _home(tmp_path: Path, roles: list[str]) -> Path:
    home = tmp_path / "vangogh"
    (home / "cache").mkdir(parents=True)
    (home / "token").write_text("tok-test", encoding="utf-8")
    for role in roles:
        (home / "cache" / f"{role}.json").write_text(
            json.dumps({"role": role, "version": "1", "system_prompt": "p"}), encoding="utf-8")
    return home


def _run(script: str, home: Path, gateway: str, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    env = {**os.environ, "VANGOGH_HOME": str(home), "HOME": str(home.parent), "VANGOGH_GATEWAY_URL": gateway,
           "PYTHONPATH": f"{SHARED}{os.pathsep}{COMMANDS}"}
    return subprocess.run([sys.executable, str(COMMANDS / script), *args], capture_output=True, text=True,
                          env=env, check=False, timeout=timeout)


def test_role_status_does_not_claim_up_to_date_when_gateway_is_down(tmp_path: Path) -> None:
    res = _run("role_status.py", _home(tmp_path, ["r1", "r2"]), "http://127.0.0.1:9")
    assert "网关侧：读取失败" in res.stdout, res.stdout + res.stderr
    assert "已是最新" not in res.stdout
    assert res.stdout.count("网关状态未知") == 2


def test_http_timeout_is_labelled_as_timeout_not_network_down() -> None:
    sys.path.insert(0, str(SHARED))
    try:
        import vangogh_http
    finally:
        sys.path.remove(str(SHARED))

    class Slow(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            time.sleep(1.5)

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        slow = vangogh_http.call_tool(f"http://127.0.0.1:{server.server_port}", "t", "x", {}, 0.3)
    finally:
        server.shutdown()
    assert slow.timed_out and "超时" in slow.hint() and "VPN" not in slow.hint()
    down = vangogh_http.call_tool("http://127.0.0.1:9", "t", "x", {}, 2)
    assert down.kind == "network" and not down.timed_out and "VPN" in down.hint()


def _load_ask(monkeypatch, tmp_path: Path, roles: list[str], remote: list[dict]):
    import importlib.util
    from types import SimpleNamespace

    monkeypatch.setenv("VANGOGH_HOME", str(_home(tmp_path, roles)))
    monkeypatch.setenv("VANGOGH_GATEWAY_URL", "http://127.0.0.1:9")
    monkeypatch.syspath_prepend(str(SHARED))
    monkeypatch.syspath_prepend(str(COMMANDS))
    spec = importlib.util.spec_from_file_location("ask_under_test", COMMANDS / "ask.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    steps = [SimpleNamespace(ok=True, name=n, detail="", data=d) for n, d in (("握手", None), ("工具", None), ("角色", remote))]
    monkeypatch.setattr(mod, "run_probe", lambda gateway, token: steps)
    return mod


def test_ask_reports_slow_probe_as_timeout(tmp_path: Path, monkeypatch, capsys) -> None:
    """慢探测必须报「探测超时」，不能报成「连不上网关，请检查 VPN」；单个请求只给剩余时间。"""
    mod = _load_ask(monkeypatch, tmp_path, ["slow", "fast"],
                    [{"code": "slow", "current_version": "1"}, {"code": "fast", "current_version": "1"}])
    import vangogh_http

    timeouts = []

    def fake_call(gateway, token, tool, body, timeout=10.0):
        timeouts.append(timeout)
        if body["role_code"] == "slow":
            return vangogh_http.GatewayResult(0, None, "network", "timeout")
        return vangogh_http.GatewayResult(200, {"tables_ok": ["t1"], "tables_unreachable": []}, "ok")

    monkeypatch.setattr(mod, "call_tool", fake_call)
    monkeypatch.setattr(sys, "argv", ["ask.py", "问题"])
    mod.main()
    out = capsys.readouterr().out
    assert "- slow: 探测超时" in out and "连不上网关" not in out
    assert "- fast: 可达 1 张" in out
    assert timeouts and all(t <= mod.PROBE_TOTAL_SECONDS for t in timeouts)


def test_ask_mentions_new_grant_when_all_cached_roles_revoked(tmp_path: Path, monkeypatch, capsys) -> None:
    """本机角色全被撤销、同时有新授权角色：要把新角色说出来，不能只说「没有可用角色」。"""
    mod = _load_ask(monkeypatch, tmp_path, ["old"], [{"code": "fresh", "current_version": "1"}])
    monkeypatch.setattr(sys, "argv", ["ask.py", "问题"])
    with pytest.raises(SystemExit):
        mod.main()
    out = capsys.readouterr()
    assert "新授权角色 fresh" in out.out + out.err
