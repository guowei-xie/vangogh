"""_shared/vangogh_export.py：明细导出走 REST 写本地 CSV，只打印摘要，token 不外泄。"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import vangogh_export

TOKEN = "tok_SECRET_abc123"


class _Gateway:
    def __init__(self, status: int, body: dict) -> None:
        self.status, self.body, self.seen = status, body, []
        gw = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                gw.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                "ua": self.headers.get("User-Agent"), "body": json.loads(self.rfile.read(n))})
                raw = json.dumps(gw.body).encode()
                self.send_response(gw.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Retry-After", "0")
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *a):
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"

    def close(self):
        self.srv.shutdown()


@pytest.fixture
def sql_file(tmp_path):
    p = tmp_path / "q.sql"
    p.write_text("SELECT id, name FROM t ORDER BY id", encoding="utf-8")
    return p


def _main(gw, sql_file, tmp_path, *extra):
    out = tmp_path / "vangogh-exports"
    argv = ["--role", "r1", "--sql-file", str(sql_file), "--name", "秋季 明细/x", "--out-dir", str(out), *extra]
    return vangogh_export.main(argv, gateway=gw.url, token=TOKEN), out


def test_export_writes_csv_and_prints_summary(tmp_path, sql_file, capsys):
    rows = [[i, f"名{i}", None] for i in range(1, 9)]
    gw = _Gateway(200, {"columns": ["id", "name", "memo"], "rows": rows, "truncated": False})
    try:
        code, out = _main(gw, sql_file, tmp_path)
    finally:
        gw.close()
    assert code == 0
    (csv_path,) = list(out.glob("*.csv"))
    assert "秋季_明细_x" in csv_path.name
    raw = csv_path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "Excel 打开不乱码要 BOM"
    lines = raw.decode("utf-8-sig").splitlines()
    assert lines[0] == "id,name,memo" and lines[1] == "1,名1," and len(lines) == 9
    assert (out / ".gitignore").read_text() == "*\n"
    printed = capsys.readouterr()
    assert "行数: 8" in printed.out and "完整: 是" in printed.out
    assert printed.out.count("名") <= 5 + 1, "只预览前 5 行"
    assert TOKEN not in printed.out + printed.err
    req = gw.seen[0]
    assert req["path"] == "/mcp/v1/run_query"
    assert req["body"] == {"role_code": "r1", "sql": "SELECT id, name FROM t ORDER BY id"}
    assert req["ua"].startswith("vangogh-claude-export/")


@pytest.mark.parametrize("flags", [
    {"auto_limit_applied": True}, {"auto_limit_truncated": True}, {"truncate_reason": "size_limit"},
])
def test_export_warns_when_capped_by_platform(tmp_path, sql_file, capsys, flags):
    gw = _Gateway(200, {"columns": ["id"], "rows": [[1]], "truncated": True, "effective_limit": 1, **flags})
    try:
        code, _ = _main(gw, sql_file, tmp_path)
    finally:
        gw.close()
    assert code == 0 and "分别导出" in capsys.readouterr().out


def test_export_user_limit_is_not_reported_as_incomplete(tmp_path, sql_file, capsys):
    """返回行数等于用户自己写的 LIMIT 时网关也标 truncated，但文件就是用户要的那么多行。"""
    gw = _Gateway(200, {"columns": ["id"], "rows": [[1]], "truncated": True, "truncate_reason": "row_limit",
                        "effective_limit": 20000, "auto_limit_applied": False, "auto_limit_truncated": False})
    try:
        code, _ = _main(gw, sql_file, tmp_path)
    finally:
        gw.close()
    out = capsys.readouterr().out
    assert code == 0 and "完整: 是（按 SQL 里写的 LIMIT 20000 导出" in out and "分别导出" not in out


@pytest.mark.parametrize(
    ("status", "kind_code"),
    [(401, 3), (429, 4), (400, 5)],
)
def test_export_error_exit_codes(tmp_path, sql_file, capsys, status, kind_code):
    gw = _Gateway(status, {"error": {"code": "BAD_SQL", "message": "列不存在", "hint": "先 describe_table"}})
    try:
        code, out = _main(gw, sql_file, tmp_path)
    finally:
        gw.close()
    assert code == kind_code
    assert not out.exists() or not list(out.glob("*.csv"))
    err = capsys.readouterr().err
    assert TOKEN not in err
    if status == 400:
        assert "BAD_SQL" in err and "列不存在" in err


def test_export_network_and_config_errors(tmp_path, sql_file):
    argv = ["--role", "r1", "--sql-file", str(sql_file), "--out-dir", str(tmp_path / "o")]
    assert vangogh_export.main(argv, gateway="http://127.0.0.1:1", token=TOKEN) == 6
    assert vangogh_export.run("", "", "r1", "SELECT 1", tmp_path, "x") == 2
    assert vangogh_export.main(["--role", "r1", "--sql-file", str(tmp_path / "nope.sql")],
                            gateway="http://x", token=TOKEN) == 2
