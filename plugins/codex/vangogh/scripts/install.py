"""Register a local marketplace and one native Streamable HTTP server."""

import json
import os
import queue
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Thread

from local_config import HOME, ROOT, STATE, WINDOWS, atomic_write, gateway_url, read_text

MARKETPLACE = "vangogh-local"
PLUGIN = f"vangogh@{MARKETPLACE}"
SERVER = "vangogh"
TOOL_TIMEOUT_SEC = 60


def codex_executable():
    codex = os.environ.get("VANGOGH_CODEX") or shutil.which("codex")
    if not codex:
        raise ValueError("请在安装了 codex CLI 的终端运行安装，或设置 VANGOGH_CODEX")
    return codex


def windows_quote(value):
    """cmd /C 与 PowerShell 都认的双引号包裹；Windows 路径本身不含双引号。"""
    if '"' in value:
        raise ValueError(f"路径中含有双引号，无法安装：{value}")
    return f'"{value}"'


def headers_helper(plugin, gateway):
    if not WINDOWS:
        return shlex.join(["/usr/bin/env", f"VANGOGH_HOME={HOME}", "/bin/sh",
                           str(plugin / "scripts/headers.sh"), gateway])
    # Codex 在 Windows 上用 cmd /C 执行 helper，且不传 HOME/VANGOGH_HOME：解释器和 VANGOGH_HOME 都写成绝对路径
    return " ".join(windows_quote(part) for part in (
        sys.executable, "-I", str(plugin / "scripts" / "headers.py"), "--home", str(HOME), gateway,
    ))


def pin_windows_hooks(plugin):
    """Windows 上 hook 走 commandWindows（PowerShell 执行）。包里写的是 PATH 上的 python，
    这里换成运行安装器的这一个解释器：不依赖 PATH，也避开应用商店的 python 占位程序。"""
    path = plugin / "hooks" / "hooks.json"
    config = json.loads(read_text(path))
    for groups in config["hooks"].values():
        for group in groups:
            for hook in group["hooks"]:
                command = hook.get("commandWindows", "")
                if command.startswith("python "):
                    hook["commandWindows"] = f"& {windows_quote(sys.executable)} " + command[len("python "):]
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def configure_server(command, settings):
    """Use Codex's config API so unrelated user settings are preserved."""
    with subprocess.Popen(
        [command, "app-server", "--listen", "stdio://"], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
    ) as server:
        replies = queue.Queue()

        def receive():
            for line in server.stdout:
                try:
                    replies.put(json.loads(line))
                except ValueError:
                    continue
            replies.put(None)

        Thread(target=receive, daemon=True).start()

        def send(message):
            server.stdin.write(json.dumps(message) + "\n")
            server.stdin.flush()

        def call(number, method, params):
            send({"id": number, "method": method, "params": params})
            while True:
                response = replies.get(timeout=15)
                if response is None or (response.get("id") == number and "error" in response):
                    raise ValueError(f"Codex 配置接口调用失败：{method}")
                if response.get("id") == number:
                    return response["result"]

        try:
            call(1, "initialize", {"clientInfo": {"name": "vangogh-installer", "version": "1"}})
            send({"method": "initialized"})
            existing = call(2, "config/read", {"includeLayers": False})["config"]
            current = (existing.get("mcp_servers") or {}).get(SERVER)
            if current and current != settings:
                helper = current.get("http_headers_helper", "")
                if helper not in {settings["http_headers_helper"], read_text(STATE / "mcp-helper")}:
                    raise ValueError("Codex 已有另一个 vangogh MCP 配置，请先在 Codex 中核对并移除它")
            key = f"mcp_servers.{SERVER}"
            if current:
                call(3, "config/batchWrite", {"edits": [
                    {"keyPath": f"{key}.{field}", "value": value, "mergeStrategy": "upsert"}
                    for field, value in settings.items()
                ]})
            else:
                call(3, "config/value/write", {
                    "keyPath": key, "value": settings, "mergeStrategy": "replace",
                })
        except queue.Empty as exc:
            raise ValueError("Codex 配置接口响应超时") from exc
        finally:
            server.terminate()


def install(url):
    codex = codex_executable()
    gateway = gateway_url(url)
    previous_gateway = read_text(STATE / "gateway")
    if previous_gateway and previous_gateway != gateway and (HOME / "token").is_file():
        raise ValueError("此 VANGOGH_HOME 已配置其他网关。请为不同网关使用独立的 VANGOGH_HOME")
    source = STATE / "marketplace"
    plugin = source / "vangogh"
    if ROOT == plugin or plugin in ROOT.parents or source in ROOT.parents:
        raise ValueError("请从独立解压目录运行安装器")
    manifest = {
        "name": MARKETPLACE,
        "interface": {"displayName": "vangogh"},
        "plugins": [{
            "name": "vangogh", "source": {"source": "local", "path": "./vangogh"},
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
            "category": "Productivity",
        }],
    }
    source.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=source) as temporary:
        staged = Path(temporary) / "vangogh"
        backup = staged.with_name("previous")
        shutil.copytree(ROOT, staged, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        if WINDOWS:
            pin_windows_hooks(staged)
        if plugin.exists():
            plugin.replace(backup)
        try:
            staged.replace(plugin)
        except OSError:
            if backup.exists():
                backup.replace(plugin)
            raise
    atomic_write(source / ".agents/plugins/marketplace.json", json.dumps(manifest, ensure_ascii=False))
    subprocess.run([codex, "plugin", "marketplace", "add", str(source)], check=True, timeout=60)
    subprocess.run([codex, "plugin", "add", PLUGIN], check=True, timeout=60)

    helper = headers_helper(plugin, gateway)
    # 工具超时：网关单次查询最长约 40 秒（远程数据源上限），留 20 秒余量
    configure_server(codex, {"url": gateway + "/mcp/v1", "http_headers_helper": helper,
                             "tool_timeout_sec": TOOL_TIMEOUT_SEC})
    atomic_write(STATE / "mcp-helper", helper + "\n")
    atomic_write(STATE / "gateway", gateway + "\n")
    atomic_write(STATE / "python", sys.executable + "\n")
    print("插件已登记。配置 token 后，重启 Codex，审阅 hooks 并运行 vangogh-doctor。")
