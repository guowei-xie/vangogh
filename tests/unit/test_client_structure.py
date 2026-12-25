"""客户端结构与稳健性。

- headersHelper（scripts/mcp_headers.sh）：token 只在 ~/.vangogh/token，连接时现取；
- 请求头带真实插件版本（_shared/vangogh_version.py）；
- token-set 写完即生效，不再改任何配置；
- bootstrap：data-collector 远程停用的识别、编号校验、staging 清理不误删待换上的新包；
- 构建产物：根目录 plugin.json 兼容副本、.mcp.json 写好真实地址且没有 token、不带角色技能。

bootstrap 用假 curl（按 URL 分发响应）在沙箱 VANGOGH_HOME 里跑，不连任何真实网关。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN = REPO_ROOT / "plugins" / "claude-code" / "vangogh"
SHARED = REPO_ROOT / "plugins" / "_shared"
HELPER = PLUGIN / "scripts" / "mcp_headers.sh"

posix_only = pytest.mark.skipif(os.name == "nt", reason="shell 脚本")


# --- headersHelper ---------------------------------------------------------------


def _helper(home: Path) -> subprocess.CompletedProcess:
    # 故意带上 VANGOGH_TOKEN：Claude Code 会剥掉这类变量，helper 也不能依赖它
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home.parent), "VANGOGH_HOME": str(home), "VANGOGH_TOKEN": "env-tok"}
    return subprocess.run(["sh", str(HELPER)], capture_output=True, text=True, env=env, check=False)


@posix_only
def test_helper_prints_bearer_header_from_token_file(tmp_path: Path) -> None:
    home = tmp_path / "vangogh"
    home.mkdir()
    (home / "token").write_text("abc_DEF-1.2\r\n", encoding="utf-8")
    res = _helper(home)
    assert res.returncode == 0, res.stderr
    version = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    assert json.loads(res.stdout) == {
        "Authorization": "Bearer abc_DEF-1.2",
        "X-Vangogh-Client": f"vangogh-claude-code/{version}",
    }


@posix_only
def test_helper_client_header_falls_back_to_unknown(tmp_path: Path) -> None:
    """插件描述文件缺失或版本含怪字符时记 unknown，不能把请求头 JSON 弄坏。"""
    import shutil

    plugin = tmp_path / "plugin"
    (plugin / "scripts").mkdir(parents=True)
    shutil.copy(HELPER, plugin / "scripts" / "mcp_headers.sh")
    home = tmp_path / "vangogh"
    home.mkdir()
    (home / "token").write_text("tok", encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "VANGOGH_HOME": str(home)}
    run = lambda: subprocess.run(["sh", str(plugin / "scripts" / "mcp_headers.sh")],  # noqa: E731
                                 capture_output=True, text=True, env=env, check=True)
    assert json.loads(run().stdout)["X-Vangogh-Client"] == "vangogh-claude-code/unknown"
    (plugin / "plugin.json").write_text('{"version": "1.0\\"x"}', encoding="utf-8")
    assert json.loads(run().stdout)["X-Vangogh-Client"] == "vangogh-claude-code/unknown"


@posix_only
def test_helper_without_token_fails_with_hint(tmp_path: Path) -> None:
    home = tmp_path / "vangogh"
    home.mkdir()
    res = _helper(home)
    assert res.returncode != 0
    assert res.stdout == ""
    assert "token-set" in res.stderr


@posix_only
@pytest.mark.parametrize("bad", ["two words", 'quo"te', "", "semi;colon"])
def test_helper_rejects_malformed_token(tmp_path: Path, bad: str) -> None:
    """含空格、引号等的 token 会把 JSON 请求头弄坏，宁可报错。"""
    home = tmp_path / "vangogh"
    home.mkdir()
    (home / "token").write_text(bad, encoding="utf-8")
    res = _helper(home)
    assert res.returncode != 0
    assert res.stdout == ""


# --- 版本号 ------------------------------------------------------------------------


def test_user_agent_carries_real_plugin_version(tmp_path: Path) -> None:
    sys.path.insert(0, str(SHARED))
    import vangogh_version

    expected = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    assert vangogh_version.plugin_version(PLUGIN) == expected
    assert vangogh_version.user_agent("doctor", PLUGIN) == f"vangogh-doctor/{expected}"
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "plugin.json").write_text('{"version":"0.0.9"}', encoding="utf-8")
    assert vangogh_version.plugin_version(legacy) == "0.0.9", "旧安装只有根目录 plugin.json"


def test_no_hardcoded_client_versions_left() -> None:
    """以前 doctor / sync_pref 等写死 0.1.0，网关审计看不出用户跑的是哪一版。"""
    out = subprocess.run(
        ["git", "grep", "-n", "-E", r"vangogh-[a-z-]+/0\.[0-9]+\.[0-9]+", "--", "plugins"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=False,
    ).stdout
    assert out == "", out


# --- token-set ---------------------------------------------------------------------


def _token_set(tmp_path: Path, token: str) -> subprocess.CompletedProcess:
    home = tmp_path / "vangogh"
    env = {**os.environ, "VANGOGH_HOME": str(home), "HOME": str(tmp_path), "VANGOGH_GATEWAY_URL": ""}
    env.pop("VANGOGH_GATEWAY_URL")
    return subprocess.run(
        [sys.executable, str(PLUGIN / "scripts" / "commands" / "token_set.py"), token],
        capture_output=True, text=True, env=env, check=False,
    )


def test_token_set_writes_file_only(tmp_path: Path) -> None:
    plugin_mcp_before = (PLUGIN / ".mcp.json").read_bytes()
    res = _token_set(tmp_path, "tok_new-1")
    assert "不用重启" in res.stdout, res.stdout + res.stderr
    token = tmp_path / "vangogh" / "token"
    assert token.read_text(encoding="utf-8") == "tok_new-1"
    if os.name == "posix":
        assert oct(token.stat().st_mode)[-3:] == "600"
    assert (PLUGIN / ".mcp.json").read_bytes() == plugin_mcp_before, "不再改写任何 MCP 配置"


def test_token_set_rejects_malformed(tmp_path: Path) -> None:
    res = _token_set(tmp_path, "bad token")
    assert "[FAIL]" in res.stdout
    assert not (tmp_path / "vangogh" / "token").exists()


def _token_set_against(tmp_path: Path, token: str, status: int | None) -> subprocess.CompletedProcess:
    """起一个本机假网关（status=None 表示端口关着），验证「先验证再落盘」。"""
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = b"[]" if status == 200 else b'{"error":{"code":"X"}}'
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = None
    url = "http://127.0.0.1:9"
    if status is not None:
        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"
    home = tmp_path / "vangogh"
    home.mkdir(exist_ok=True)
    (home / "token").write_text("tok_good", encoding="utf-8")
    env = {**os.environ, "VANGOGH_HOME": str(home), "HOME": str(tmp_path), "VANGOGH_GATEWAY_URL": url}
    try:
        return subprocess.run(
            [sys.executable, str(PLUGIN / "scripts" / "commands" / "token_set.py"), token],
            capture_output=True, text=True, env=env, check=False, timeout=60,
        )
    finally:
        if server:
            server.shutdown()


def test_token_set_keeps_old_token_when_new_one_is_rejected(tmp_path: Path) -> None:
    """坏 token 不能先覆盖好 token 再去验证。"""
    res = _token_set_against(tmp_path, "tok_bad", 401)
    assert "[FAIL]" in res.stdout and "保持不变" in res.stdout
    assert (tmp_path / "vangogh" / "token").read_text(encoding="utf-8") == "tok_good"


def test_token_set_writes_when_verified_or_gateway_unreachable(tmp_path: Path) -> None:
    res = _token_set_against(tmp_path, "tok_new", 200)
    assert "验证通过" in res.stdout
    assert (tmp_path / "vangogh" / "token").read_text(encoding="utf-8") == "tok_new"
    # 网关连不上：没法验证，照写并说明，不能把用户卡在离线状态
    res = _token_set_against(tmp_path, "tok_offline", None)
    assert "[WARN]" in res.stdout
    assert (tmp_path / "vangogh" / "token").read_text(encoding="utf-8") == "tok_offline"


def test_token_set_rejects_token_split_by_spaces(tmp_path: Path) -> None:
    home = tmp_path / "vangogh"
    env = {k: v for k, v in os.environ.items() if k != "VANGOGH_GATEWAY_URL"}
    env.update(VANGOGH_HOME=str(home), HOME=str(tmp_path))
    res = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "commands" / "token_set.py"), "tok", "part2"],
                         capture_output=True, text=True, env=env, check=False)
    assert "[FAIL]" in res.stdout and not (home / "token").exists()


# --- bootstrap（假 curl） -----------------------------------------------------------

FAKE_CURL = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
url = next((a for a in args if a.startswith("http")), "")
fmt = args[args.index("-w") + 1] if "-w" in args else None
ua = args[args.index("-A") + 1] if "-A" in args else ""
with open(os.environ["FAKE_CURL_LOG"], "a") as log:
    log.write(json.dumps({"url": url, "ua": ua}) + "\n")
routes = json.load(open(os.environ["FAKE_CURL_ROUTES"]))
code, body = 404, '{"error":{"code":"TOOL_NOT_FOUND"}}'
for suffix, (c, b) in routes.items():
    if url.endswith(suffix):
        code, body = c, b if isinstance(b, str) else json.dumps(b, ensure_ascii=False)
        break
sys.stdout.write(body)
if fmt:
    sys.stdout.write(fmt.replace("\\n", "\n").replace("%{http_code}", str(code)))
sys.exit(0 if code < 400 or "-f" not in "".join(a for a in args if a.startswith("-") and not a.startswith("--")) else 22)
'''


def _bootstrap(tmp_path: Path, routes: dict, prepare=None,
               extra_env: dict | None = None) -> tuple[subprocess.CompletedProcess, Path, list[dict]]:
    plugin = tmp_path / "plugin"
    if not plugin.exists():
        shutil.copytree(PLUGIN, plugin, ignore=shutil.ignore_patterns("vangogh-role-*", "agents"))
        shutil.copytree(SHARED, plugin / "scripts" / "_shared")
    home = tmp_path / "vangogh"
    (home / "cache").mkdir(parents=True, exist_ok=True)
    (home / "token").write_text("tok-test", encoding="utf-8")
    if prepare:
        prepare(home)
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    curl = bindir / "curl"
    curl.write_text(FAKE_CURL, encoding="utf-8")
    curl.chmod(0o755)
    (tmp_path / "routes.json").write_text(json.dumps(routes, ensure_ascii=False), encoding="utf-8")
    log = tmp_path / "curl.log"
    log.write_text("", encoding="utf-8")
    env = {
        "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "HOME": str(tmp_path), "VANGOGH_HOME": str(home),
        # 关着的本机端口：自动更新 / 偏好同步走 urllib，立即连接失败，不出网
        "VANGOGH_GATEWAY_URL": "http://127.0.0.1:9",
        "VANGOGH_AUTO_UPDATE": "0",
        "FAKE_CURL_ROUTES": str(tmp_path / "routes.json"), "FAKE_CURL_LOG": str(log),
    }
    env.update(extra_env or {})
    res = subprocess.run(["bash", str(plugin / "scripts" / "bootstrap.sh")], capture_output=True, text=True,
                         env=env, timeout=120, check=False)
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
    return res, home, calls


def _role_routes(dc) -> dict:
    return {
        "/list_role_packs": (200, [{"code": "r1", "current_version": "1"}, {"code": "../evil", "current_version": "1"}]),
        "/get_role_pack": (200, {"role": "r1", "version": "1", "system_prompt": "p"}),
        "/get_system_agent": dc,
    }


@posix_only
def test_bootstrap_disables_collector_on_system_agent_not_found(tmp_path: Path) -> None:
    def seed(home: Path) -> None:
        (home / "cache" / "system-agent-data-collector.md").write_text("old", encoding="utf-8")
        (home / "cache" / "system-agent-data-collector.checksum").write_text("c", encoding="utf-8")

    res, home, calls = _bootstrap(
        tmp_path, _role_routes((404, {"error": {"code": "SYSTEM_AGENT_NOT_FOUND"}})), prepare=seed)
    assert (home / "cache" / "data-collector.disabled").exists(), res.stderr
    assert not (home / "cache" / "system-agent-data-collector.md").exists()
    assert (home / "cache" / "r1.json").is_file()
    # 不合规的角色编码不拼进文件名
    assert not list(tmp_path.rglob("evil*"))
    version = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    assert calls and all(c["ua"] == f"vangogh-bootstrap/{version}" for c in calls), calls


@posix_only
def test_bootstrap_role_without_version_does_not_drop_the_batch(tmp_path: Path) -> None:
    """版本号是 null 的角色（还没发布过版本）不能让整批角色都不拉。"""
    routes = _role_routes((404, {"error": {"code": "OTHER"}}))
    routes["/list_role_packs"] = (200, [{"code": "r0", "current_version": None}, {"code": "r1", "current_version": "1"},
                                         {"current_version": "1"}])
    res, home, calls = _bootstrap(tmp_path, routes)
    assert sum(c["url"].endswith("/get_role_pack") for c in calls) == 2, res.stderr
    assert "角色缓存：更新" in res.stderr and "角色缓存：；" not in res.stderr
    assert "没有编码的角色记录" in res.stderr


@posix_only
def test_bootstrap_stops_fetching_after_budget(tmp_path: Path) -> None:
    """网关慢时到总时限就停，剩下的角色沿用本地缓存，不把会话启动钩子拖到被终止。"""
    res, home, calls = _bootstrap(tmp_path, _role_routes((404, {"error": {"code": "OTHER"}})),
                                  extra_env={"VANGOGH_BOOT_BUDGET_SECONDS": "0"})
    assert not any(c["url"].endswith("/get_role_pack") for c in calls)
    assert "沿用本地缓存 r1" in res.stderr


SHELL_VAR_THEN_WIDE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*[^\x00-\x7F]")


def test_shell_vars_followed_by_wide_chars_use_braces() -> None:
    """bash 3.2（macOS 自带）在 UTF-8 locale 下会把 "$VAR（" 里全角字符的首字节吞进变量名：必须写成 ${VAR}。"""
    hits = []
    for path in sorted((REPO_ROOT / "plugins").rglob("*.sh")) + sorted((REPO_ROOT / "scripts").glob("*.sh")):
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.lstrip().startswith("#") and SHELL_VAR_THEN_WIDE.search(line):
                hits.append(f"{path.relative_to(REPO_ROOT)}:{no}")
    assert not hits, hits


def test_session_start_hook_declares_timeout() -> None:
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    assert hooks["hooks"]["SessionStart"][0]["hooks"][0]["timeout"] >= 60


@posix_only
def test_bootstrap_keeps_collector_cache_on_other_404(tmp_path: Path) -> None:
    def seed(home: Path) -> None:
        (home / "cache" / "system-agent-data-collector.md").write_text("old", encoding="utf-8")

    _res, home, _ = _bootstrap(tmp_path, _role_routes((404, {"error": {"code": "TOOL_NOT_FOUND"}})), prepare=seed)
    assert not (home / "cache" / "data-collector.disabled").exists()
    assert (home / "cache" / "system-agent-data-collector.md").read_text(encoding="utf-8") == "old"


@posix_only
def test_bootstrap_reenables_collector_when_published_again(tmp_path: Path) -> None:
    def seed(home: Path) -> None:
        (home / "cache" / "data-collector.disabled").write_text("", encoding="utf-8")

    _res, home, _ = _bootstrap(
        tmp_path, _role_routes((200, {"status": "updated", "content_md": "新规则", "checksum": "n"})), prepare=seed)
    assert not (home / "cache" / "data-collector.disabled").exists()
    assert (home / "cache" / "system-agent-data-collector.md").read_text(encoding="utf-8") == "新规则"


@posix_only
def test_bootstrap_staging_cleanup_spares_prepared_update(tmp_path: Path) -> None:
    """以前递归删 7 天没改过的文件，会把已下载待换上的插件包和 ready 标记一起删掉。"""
    old = time.time() - 30 * 86400

    def seed(home: Path) -> None:
        staging = home / ".staging"
        pkg = staging / "claude-9.9.9" / "scripts"
        pkg.mkdir(parents=True)
        for path in (pkg / "bootstrap.sh", staging / "claude.ready.json", staging / "skip-claude.json",
                     staging / "stale-batch.json"):
            path.write_text("{}", encoding="utf-8")
            os.utime(path, (old, old))

    _res, home, _ = _bootstrap(tmp_path, _role_routes((200, {"status": "not_modified"})), prepare=seed)
    staging = home / ".staging"
    assert (staging / "claude-9.9.9" / "scripts" / "bootstrap.sh").exists()
    assert (staging / "claude.ready.json").exists() and (staging / "skip-claude.json").exists()
    assert not (staging / "stale-batch.json").exists(), "过期的反馈批次暂存照旧清掉"


def test_bootstrap_only_prepares_updates_and_gives_up_fast_when_unreachable() -> None:
    """新开会话时不当场换包（换包留给下一次启动的 --apply-if-ready），连不上网关几秒内放弃。"""
    text = (PLUGIN / "scripts" / "bootstrap.sh").read_text(encoding="utf-8")
    assert '"$SELF_UPDATE" --prepare --kind claude' in text
    assert "--auto" not in text
    assert '--connect-timeout "$CONNECT_TIMEOUT_SECONDS"' in text
    assert 'BOOT_BUDGET_SECONDS="${VANGOGH_BOOT_BUDGET_SECONDS:-10}"' in text
    # 偏好拉取排在角色清单之后：连不上网关时脚本已经退出，不会再多等一次偏好接口的超时
    assert text.index('gateway_curl "list_role_packs"') < text.index('"$SYNC_PREF" pull')
    hook = (PLUGIN / "hooks" / "session-start.sh").read_text(encoding="utf-8")
    assert "--apply-if-ready --kind claude" in hook


@posix_only
def test_bootstrap_does_not_touch_mcp_config(tmp_path: Path) -> None:
    _bootstrap(tmp_path, _role_routes((200, {"status": "not_modified"})))
    mcp = (tmp_path / "plugin" / ".mcp.json").read_text(encoding="utf-8")
    assert mcp == (PLUGIN / ".mcp.json").read_text(encoding="utf-8"), "会话启动不再重写 MCP 配置"
    assert "tok-test" not in mcp


# --- 构建产物 -----------------------------------------------------------------------


@posix_only
def test_release_build_artifact_shape(tmp_path: Path) -> None:
    """构建产物：根目录 plugin.json 兼容副本（旧版更新器要它）、.mcp.json 是真实地址且无 token、
    data-collector 从模板生成、不带任何角色技能。"""
    out = tmp_path / "out"
    script = (REPO_ROOT / "scripts" / "build_plugin_release.sh").read_text(encoding="utf-8")
    assert "VANGOGH_RELEASE_OUT_DIR" in script, "构建必须能输出到临时目录，否则这个测试会覆盖本地发布物"
    env = {**os.environ, "VANGOGH_RELEASE_GATEWAY_URL": "https://gw.example.test/vangogh",
           "VANGOGH_RELEASE_OUT_DIR": str(out), "VANGOGH_RELEASE_ADMIN_BASE_URL": "https://admin.example.test"}
    res = subprocess.run(["bash", str(REPO_ROOT / "scripts" / "build_plugin_release.sh"), "claude-code"],
                         cwd=REPO_ROOT, capture_output=True, text=True, env=env, timeout=300, check=False)
    assert res.returncode == 0, res.stderr[-2000:]
    tars = list(out.rglob("vangogh-plugin-latest.tar.gz"))
    assert tars, list(out.rglob("*"))
    with tarfile.open(tars[0]) as archive:
        names = {m.name.split("/", 1)[1] for m in archive.getmembers() if "/" in m.name}
        root_manifest = json.load(archive.extractfile(next(m for m in archive.getmembers()
                                                           if m.name.endswith("/plugin.json")
                                                           and m.name.count("/") == 1)))
        mcp = json.load(archive.extractfile(next(m for m in archive.getmembers() if m.name.endswith("/.mcp.json"))))
    assert {".claude-plugin/plugin.json", "plugin.json", "scripts/mcp_headers.sh",
            "agents/data-collector.md"} <= names
    assert root_manifest["version"]
    server = mcp["mcpServers"]["vangogh"]
    assert server["url"] == "https://gw.example.test/vangogh/mcp/v1"
    assert "headers" not in server and server["headersHelper"]
    assert not any(n.startswith("skills/vangogh-role-") for n in names)
    # 安装脚本的编码：.ps1 必须带 UTF-8 BOM（Windows PowerShell 5.1 对无 BOM 文件按 GBK 解析，中文会变成
    # 语法错误）；.sh 和安装文档不能带（带了 bash 会把首行当成未知命令）。下载目录和包内两份都查。
    bom = b"\xef\xbb\xbf"
    with tarfile.open(tars[0]) as archive:
        packed = {m.name.rsplit("/", 1)[-1]: archive.extractfile(m).read()
                  for m in archive.getmembers() if m.name.endswith(("/scripts/install-desktop.ps1",
                                                                    "/scripts/install-desktop.sh"))}
    published = {f.name: f.read_bytes() for f in tars[0].parent.iterdir()
                 if f.name in ("install-desktop.ps1", "install-desktop.sh", "INSTALL.md")}
    assert set(published) == {"install-desktop.ps1", "install-desktop.sh", "INSTALL.md"}
    for where, files in (("包内", packed), ("下载目录", published)):
        for name, data in files.items():
            if name.endswith(".ps1"):
                assert data.startswith(bom) and not data[3:].startswith(bom), f"{where} {name} 应恰好带一个 BOM"
                assert b"gw.example.test" in data, f"{where} {name} 的网关占位符应已替换"
            else:
                assert not data.startswith(bom), f"{where} {name} 不能带 BOM"


def test_install_ps1_source_has_utf8_bom() -> None:
    """源码里的 ps1 也带 BOM：有人直接拿仓库里的脚本在 Windows 上跑，不经过构建。"""
    data = (PLUGIN / "scripts" / "install-desktop.ps1").read_bytes()
    assert data.startswith(b"\xef\xbb\xbf")
    data.decode("utf-8-sig")


def test_list_cached_roles_works_without_shared_dir(tmp_path: Path) -> None:
    """安装损坏、缺 scripts/_shared 时仍要读得出本地版本，否则每次启动都重拉所有角色。"""
    import shutil
    import subprocess
    import sys

    src = Path(__file__).resolve().parents[2] / "plugins" / "claude-code" / "vangogh" / "scripts" / "list_cached_roles.py"
    script = tmp_path / "a" / "b" / "c" / "scripts" / "list_cached_roles.py"  # 向上也找不到 plugins/_shared
    script.parent.mkdir(parents=True)
    shutil.copy(src, script)
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "r1.json").write_text('{"role": "r1", "version": "v1"}', encoding="utf-8")
    out = subprocess.run([sys.executable, str(script), str(cache)], capture_output=True, text=True, check=False)
    assert out.returncode == 0 and out.stdout.strip() == "r1\tv1", out.stderr
