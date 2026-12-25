"""Codex hooks and explicit vangogh operations."""

import argparse
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager, redirect_stdout
from datetime import datetime
from urllib.error import HTTPError

from local_config import (
    HOME,
    ROOT,
    SOURCE_CLIENT,
    STATE,
    TOKEN_PATTERN,
    WINDOWS,
    atomic_write,
    file_lock,
    force_utf8_io,
    gateway_url,
    plugin_command,
    read_text,
    token,
)
from roles import (
    connection_cache,
    get_tool,
    plugin_version,
    prune_connections,
    request,
    sync,
    sync_ex,
)

# 会话启动时注入的全部内容。多数会话与取数无关：偏好、采集规则、更新提示都写在各角色技能的
# 「本机说明」段和 vangogh-ask 的输出里，用到插件时模型才会读到。
RESIDENT = ("本机装有 vangogh 插件（团队业务数据取数）。仅当用户要查业务数据时，使用对应的 vangogh-role-<角色> 技能；"
            "没有合适的角色技能时先使用 vangogh-ask 技能。其余任务忽略本插件。")

SHARED = ROOT / "scripts/_shared"
if not SHARED.is_dir():
    SHARED = ROOT.parent.parent / "_shared"
sys.path.insert(0, str(SHARED))

VERSION_PATTERN = re.compile(r"(\d+)\.(\d+)\.(\d+)\Z")
DOWNLOAD = "download/codex-plugin"


def print_json(value):
    print(json.dumps(value, ensure_ascii=False))


def print_hook_json(value):
    # hook 输出只含 ASCII（中文转成 \uXXXX）：Codex 按 UTF-8 读取，Windows 控制台代码页再怎么设都不会乱码
    print(json.dumps(value))


def hook_output(event, **fields):
    print_hook_json({"hookSpecificOutput": {"hookEventName": event, **fields}})


def redirect_stdin(argv):
    """`--input-file <文件>`（可放在任意位置）：从 UTF-8 文件读本该走 stdin 的内容。
    Windows PowerShell 5.1 用管道把中文传给外部程序会变成问号，Windows 上一律用它。"""
    if "--input-file" not in argv:
        return argv
    index = argv.index("--input-file")
    if index + 1 >= len(argv):
        raise ValueError("--input-file 后面需要一个文件路径")
    path = argv[index + 1]
    sys.stdin = open(path, encoding="utf-8-sig")  # noqa: SIM115 - 进程结束时关闭
    return argv[:index] + argv[index + 2:]


@contextmanager
def state_lock():
    with file_lock(STATE / ".lock"):
        yield


def configure_preferences(url):
    os.environ.update(VANGOGH_GATEWAY_URL=url, VANGOGH_HOME=str(HOME), VANGOGH_SOURCE_CLIENT=SOURCE_CLIENT)


def prefs(url, args):
    import sync_pref

    configure_preferences(url)
    if args and args[0] == "resolve":
        # 比对与解决分歧统一走 _shared/sync_pref.py（两套客户端同一份规则）；
        # show 是旧子命令名，等同 diff。sync_pref.main 自己持锁，这里不能再锁一次。
        if len(args) != 2 or args[1] not in {"show", "local", "remote", "merged"}:
            raise ValueError("用法：pref resolve <show|local|remote|merged>")
        sub = ["diff"] if args[1] == "show" else ["resolve", args[1]]
        return sync_pref.main(["sync_pref", *sub])
    if not args or args[0] != "append":
        return sync_pref.main(["sync_pref", *args])
    with file_lock(HOME / ".sync_pref.lock"):
        from append_pref import main

        return main(["append_pref", *args[1:]])


def version_tuple(value):
    match = VERSION_PATTERN.fullmatch(value)
    if not match:
        raise ValueError("发布版本号格式不正确")
    return tuple(int(component) for component in match.groups())


def update_notice(url):
    local = json.loads(read_text(ROOT / ".codex-plugin/plugin.json"))["version"]
    remote = request(f"{url}/{DOWNLOAD}/plugin-version.json", doctor=True)["version"]
    if version_tuple(remote) > version_tuple(local):
        return (f"vangogh 可更新至 {remote}。运行 `{plugin_command('update', '--apply')}` 一条命令完成更新"
                "（要联网并写入 ~/.codex：在 Codex 里运行会请求批准，也可以请用户在自己的终端运行），"
                "完成后重启 Codex，并按提示重新审阅 vangogh 的 hook。")
    return f"vangogh {local} 已是当前发布版本。"


def doctor(url, secret):
    # Windows 没有 Unix 权限位（stat 一律报 0o666），由用户目录的 ACL 保护，不做这项检查
    for file in () if WINDOWS else (HOME / "token", STATE / "mcp-helper", STATE / "gateway", STATE / "python"):
        if file.exists() and file.stat().st_mode & 0o077:
            raise ValueError(f"{file} 权限过宽，请设为 600")
    result = request(url + "/mcp/v1", secret, {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                   "clientInfo": {"name": "vangogh-doctor", "version": plugin_version()}},
    }, doctor=True)
    if result.get("result", {}).get("serverInfo", {}).get("name") != "vangogh":
        raise ValueError("MCP 握手返回了意外的服务器信息")
    catalog = request(url + "/mcp/v1", secret, {
        "jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {},
    }, doctor=True)
    if not any(tool["name"] == "list_role_packs" for tool in catalog.get("result", {}).get("tools", [])):
        raise ValueError("MCP 工具清单缺少 list_role_packs")
    roles = request(url + "/mcp/v1/list_role_packs", secret, {}, doctor=True)
    if not isinstance(roles, list):
        raise ValueError("角色列表格式有误")
    print(f"MCP 握手及工具清单通过。可用角色 {len(roles)} 个。")
    print(f"最近一次启动 hook：{read_text(STATE / 'hook-heartbeat') or '未记录，请在 Codex 审阅 hooks'}")
    naming = json.loads(read_text(ROOT / "defaults/tool-naming.json"))
    print(f"当前会话工具的预期前缀为 {naming['expected_prefixes'][0]}。用 vangogh-ask 确认加载。")


def rotate_token(url, args=()):
    """设置或轮换 token，写入前先向网关验证。默认终端隐藏输入；`--stdin` 从标准输入读取，
    供没有终端的场景（由 Codex 代装、用户把 token 交给 Codex）使用。"""
    if list(args) == ["--stdin"]:
        secret = sys.stdin.read().strip()
    elif args:
        raise ValueError("用法：token-set [--stdin]")
    elif not sys.stdin.isatty():
        raise ValueError("请在终端直接运行 token-set 隐藏输入 token；没有终端时用 token-set --stdin 从标准输入传入")
    else:
        secret = getpass.getpass("VANGOGH token: ").strip()
    if not TOKEN_PATTERN.fullmatch(secret):
        raise ValueError("token 格式不正确")
    with state_lock():
        available = get_tool(url, secret, "list_role_packs", {})
        if not isinstance(available, list):
            raise ValueError("token 验证失败")
        atomic_write(HOME / "token", secret + "\n")
        prune_connections(connection_cache(url, secret))
        staging = HOME / ".staging/codex"
        for child in staging.glob("*"):
            if child.name != connection_cache(url, secret).name and child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
    print("token 已更新。请重启 Codex 以刷新 MCP 连接。")


def session_start():
    """同步 hook：只写心跳、注入一句常驻说明。不联网、不加锁，会话启动不用等网关。"""
    atomic_write(STATE / "hook-heartbeat", datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %z"))
    hook_output("SessionStart", additionalContext="\n" + RESIDENT + "\n")


def session_sync(url, secret):
    """异步 hook：在后台同步偏好、角色（写成角色技能）和更新提示。输出不注入，出问题只写 stderr，
    用户真正用 vangogh-ask 或角色技能时会看到具体原因。"""
    from feedback import prune_feedback

    prune_feedback(url, secret)
    configure_preferences(url)
    try:
        with redirect_stdout(sys.stderr):
            prefs(url, ["pull"])
    except (OSError, ValueError) as exc:
        print(f"个人偏好暂未同步：{exc}", file=sys.stderr)
    notes = []
    if os.environ.get("VANGOGH_AUTO_UPDATE") != "0":
        try:
            notice = update_notice(url)
            if "可更新至" in notice:
                notes.append("## 客户端更新\n" + notice + "\n回答完本轮问题后，在回复结尾用一句话把这件事告诉用户。")
        except (OSError, ValueError, KeyError):
            pass
    sync_ex(url, secret, SHARED, notes)


def ask_context(url, secret):
    """vangogh-ask 打印的内容：完整上下文，加上「有新版本」的提示（放在最后，不打断本轮问题）。"""
    context = sync(url, secret, SHARED)
    if os.environ.get("VANGOGH_AUTO_UPDATE") != "0":
        try:
            notice = update_notice(url)
            if "可更新至" in notice:
                context += "\n\n## 客户端更新\n" + notice + "\n回答完本轮问题后，在回复结尾用一句话把这件事告诉用户。"
        except (OSError, ValueError, KeyError):
            pass
    return context


def main():
    parser = argparse.ArgumentParser(prog="vangogh")
    parser.add_argument("command", choices=[
        "install", "token-set", "session-start", "session-sync", "protect", "ask",
        "doctor", "role-status", "pref", "feedback", "update", "export",
    ])
    parser.add_argument("args", nargs=argparse.REMAINDER)
    force_utf8_io()
    opts = parser.parse_args(redirect_stdin(sys.argv[1:]))
    command, args = opts.command, opts.args
    if command == "protect":
        # 兼容入口，什么都不做。写保护 hook 已在 0.2.0 删除，但重装后仍开着的旧会话会按旧配置
        # 调用它；子命令不存在时 argparse 以退出码 2 退出，而 PreToolUse 退出码 2 = 拦下这次工具调用。
        return 0
    if command == "session-start":
        session_start()
        return 0
    if command == "install":
        from install import install

        with state_lock():
            install(gateway_url(args[0] if args else ""))
        return 0
    url = gateway_url()
    if command == "token-set":
        rotate_token(url, args)
    elif command == "update":
        if args == ["--apply"]:
            # 下载、校验、解压、重装一步完成；安装器子进程自己加锁，这里不能先持锁
            from codex_setup import fetch_and_install

            return fetch_and_install(url, token_prompt=False)
        if args:
            raise ValueError("用法：update [--apply]")
        print(update_notice(url))
    elif command == "doctor":
        doctor(url, token())
    elif command == "pref":
        return prefs(url, args)
    elif command == "export":
        # 全量明细落本地 CSV（走网关脚本通道，不进模型上下文）；实现与 Claude Code 共用
        from vangogh_export import main as export_main

        return export_main(args, gateway=url, token=token(), channel="codex-export")
    else:
        with state_lock():
            secret = token()
            if command == "session-sync":
                session_sync(url, secret)
            elif command == "ask":
                print(ask_context(url, secret))
            elif command == "role-status":
                print_json(get_tool(url, secret, "list_role_packs", {}))
            elif command == "feedback":
                from feedback import feedback

                if not 1 <= len(args) <= 2:
                    raise ValueError("用法：feedback <操作> [批次 ID]")
                feedback(args[0], args[1] if len(args) > 1 else "", url, secret)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.CalledProcessError,
            subprocess.TimeoutExpired) as error:
        message = f"网关请求失败（HTTP {error.code}）" if isinstance(error, HTTPError) else str(error)
        if len(sys.argv) > 1 and sys.argv[1] == "session-sync":
            # 后台同步：输出不会被注入，只留 stderr，不让 hook 报失败
            print(f"vangogh 同步未完成：{message}", file=sys.stderr)
            sys.exit(0)
        if len(sys.argv) > 1 and sys.argv[1] == "session-start":
            print_hook_json({"systemMessage": f"vangogh 同步未完成：{message}。请运行 vangogh-doctor。"})
            sys.exit(0)
        print(f"vangogh：{message}", file=sys.stderr)
        sys.exit(1)
