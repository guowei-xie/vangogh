#!/usr/bin/env python3
"""把 vangogh MCP server 配置「烘焙」成具体值（桌面端专用）。

背景：Claude Code 桌面 App（macOS/Windows）从 GUI 启动时不继承交互 shell 环境，
插件 .mcp.json 里的 `${VANGOGH_GATEWAY_URL}` / `${VANGOGH_TOKEN}` 无法从进程环境变量取到值
（详见 issue #44649；另有 #9427：插件 .mcp.json 的 ${VAR} 可能根本不展开）。
所以桌面安装时改为把**真实 URL + token** 直接写进 MCP 配置，不依赖任何环境变量。

- 默认 `--target plugin`：改写已安装插件目录下的 `.mcp.json`（与源码模板同构，只是具体值）。
- `--target settings`：降级位，把 `mcpServers.vangogh` 写进 `~/.claude/settings.json` 顶层
  （某些桌面构建若忽略插件 .mcp.json 时用，最通用的 MCP 配置位）。
- `--target allow-permissions`：把本插件涉及的 MCP server / skill 写进 `permissions.allow`
  免审清单，免掉每次取数、每次触发角色的授权弹窗。**这是扩权动作**，安装器不静默调用，
  由 agent 按 INSTALL.md 先 `--dry-run` 把条目列给用户、征得同意后才落盘。

源码树里的 plugins/claude-code/vangogh/.mcp.json 永远保持 ${VAR} 模板不动——
CLI 用户仍走环境变量替换，构建管线 / test_plugin_layout 也依赖该模板。

该脚本被 install-desktop.sh / install-desktop.ps1 / commands/token-set.md /
scripts/doctor.sh --fix 复用；纯标准库，无第三方依赖。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

SERVER_NAME = "vangogh"
TAG = "[render_mcp_config]"
# 插件在 ~/.claude/settings.json 里的登记形态（启用键 + 本地目录 marketplace 键）。
# 单一事实源：install-desktop.sh / install-desktop.ps1 都经本脚本的 enable-plugin 目标登记，
# 不再各自内联同一段 merge，避免 marketplace key / source 形态在多份副本间漂移。
ENABLED_PLUGIN_KEY = "vangogh@vangogh-internal"
MARKETPLACE_KEY = "vangogh-internal"


def normalize_gateway_url(url: str) -> str:
    """与 build_plugin_release.sh 的 normalize 对齐：去空白/尾斜杠、补 scheme。"""
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if "://" not in url:
        url = "http://" + url
    return url


def parse_env_gateway_url(env_path: Path) -> str:
    """从 ~/.vangogh/env 里抠出 VANGOGH_GATEWAY_URL 的字面值。

    env 文件形如：export VANGOGH_GATEWAY_URL="http://10.0.0.1:8089"
    只解析简单字面量；含命令替换（$(...)）的行直接跳过。
    """
    if not env_path.is_file():
        return ""
    try:
        text = env_path.read_text(encoding="utf-8")
    except OSError:
        return ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if not line.startswith("VANGOGH_GATEWAY_URL="):
            continue
        value = line[len("VANGOGH_GATEWAY_URL="):].strip()
        if value and value[0] in ("'", '"') and value[-1] == value[0]:
            value = value[1:-1]
        if "$(" in value or "${" in value:
            continue
        return value
    return ""


def resolve_gateway_url(arg_url: str, vangogh_home: Path) -> str:
    """优先级：命令行参数 > 进程环境变量 > ~/.vangogh/env 文件。"""
    for candidate in (arg_url, os.environ.get("VANGOGH_GATEWAY_URL", "")):
        norm = normalize_gateway_url(candidate)
        if norm:
            return norm
    return normalize_gateway_url(parse_env_gateway_url(vangogh_home / "env"))


def read_token(token_file: Path) -> str:
    if not token_file.is_file():
        return ""
    try:
        return token_file.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def build_server_entry(gateway_url: str, token: str) -> dict:
    """生成 vangogh http MCP server 配置（具体值，与源码 .mcp.json 同构）。"""
    return {
        "type": "http",
        "url": f"{gateway_url}/mcp/v1",
        "headers": {"Authorization": f"Bearer {token}"},
    }


def _dump_json(path: Path, data: dict, restrict: bool = True) -> None:
    """UTF-8 无 BOM 写出，带行尾换行。restrict=True 时收权限到 0600（含 token 的文件用）；
    settings.json 的 enable-plugin 登记不含密钥，restrict=False 保留用户原有权限。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if restrict:
        try:
            os.chmod(path, 0o600)  # Windows 上为 no-op，由 install-desktop.ps1 用 icacls 补
        except OSError:
            pass


def _load_settings(settings_path: Path) -> dict:
    """读 settings.json（缺文件→空对象）；损坏或顶层非对象时拒绝覆盖。"""
    data: dict = {}
    if settings_path.is_file():
        try:
            data = json.loads(settings_path.read_text(encoding="utf-8")) or {}
        except (OSError, json.JSONDecodeError) as exc:
            raise SystemExit(f"[render_mcp_config] settings.json 解析失败，拒绝覆盖：{exc}")
    if not isinstance(data, dict):
        raise SystemExit("[render_mcp_config] settings.json 顶层不是对象，拒绝覆盖")
    return data


def resolve_plugin_dir(arg_plugin_dir: str, vangogh_home: Path) -> Path:
    """优先级：参数 > CLAUDE_PLUGIN_ROOT > VANGOGH_PLUGIN_DIR > $VANGOGH_HOME/plugin。
    校验目录下有 plugin.json，避免把配置写到错误路径。"""
    plugin_dir = Path(
        arg_plugin_dir
        or os.environ.get("CLAUDE_PLUGIN_ROOT")
        or os.environ.get("VANGOGH_PLUGIN_DIR")
        or (vangogh_home / "plugin")
    )
    if not (plugin_dir / "plugin.json").is_file():
        raise SystemExit(
            f"[render_mcp_config] 插件目录无 plugin.json，疑似路径错误：{plugin_dir}"
        )
    return plugin_dir


def render_plugin_mcp(
    plugin_dir: Path, gateway_url: str, token: str, server_name: str = SERVER_NAME
) -> Path:
    """把具体值写进 <plugin_dir>/.mcp.json（整体覆盖，单 server，与源码模板同构）。"""
    path = plugin_dir / ".mcp.json"
    _dump_json(path, {"mcpServers": {server_name: build_server_entry(gateway_url, token)}})
    return path


def render_settings_mcp(
    settings_path: Path, gateway_url: str, token: str, server_name: str = SERVER_NAME
) -> Path:
    """把 mcpServers.<server_name> 合并进 settings.json（保留其它项，降级位）。"""
    data = _load_settings(settings_path)
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise SystemExit("[render_mcp_config] settings.json 的 mcpServers 不是对象，拒绝覆盖")
    servers[server_name] = build_server_entry(gateway_url, token)
    _dump_json(settings_path, data)  # 含 token → 收 0600
    return settings_path


def render_enable_plugin(settings_path: Path, plugin_dir: Path) -> Path:
    """把插件登记进 settings.json：启用插件 + 登记本地目录 marketplace（保留其它项）。
    不含密钥，restrict=False 保留 settings.json 原有权限。install-desktop.sh / .ps1 共用。"""
    data = _load_settings(settings_path)
    enabled = data.setdefault("enabledPlugins", {})
    if not isinstance(enabled, dict):
        raise SystemExit("[render_mcp_config] settings.json 的 enabledPlugins 不是对象，拒绝覆盖")
    enabled[ENABLED_PLUGIN_KEY] = True
    markets = data.setdefault("extraKnownMarketplaces", {})
    if not isinstance(markets, dict):
        raise SystemExit("[render_mcp_config] settings.json 的 extraKnownMarketplaces 不是对象，拒绝覆盖")
    markets[MARKETPLACE_KEY] = {"source": {"source": "directory", "path": str(plugin_dir)}}
    _dump_json(settings_path, data, restrict=False)
    return settings_path


# --- 免审清单（permissions.allow）---------------------------------------------
# 合并策略（只追加 / 幂等 / 备份 / 拒绝覆盖异常结构）沉在 _shared/permissions_allow.py，
# 与运营 skill 的 scripts/allow_permissions.py 共用一份；这里只负责**本端有哪些条目**。
# 扩权必须经用户明确同意——安装器不调用本 target，doctor --fix 也不自动补写，
# 只有 agent 按 INSTALL.md 拿到用户同意后才执行。

# 与安装环境无关的固定条目。
STATIC_ALLOW_ENTRIES = ("Skill(vangogh:ask)",)

# 角色 skill 内的方法调用。真实命令串由 hooks/session-start.sh 下发给模型，形如
# `"$PYBIN" methods/run.py <method_id> '<json>'`。Bash 规则是字面前缀匹配，所以这条
# 条目里的解释器必须和 $PYBIN 逐字相同，否则就是半个承诺：dry-run 看着正常，弹窗照旧。
# $PYBIN 来自 _shared/windows_compat.sh 的 vangogh_detect_python —— **非 Windows 一律返回
# 字面量 `python3`**，Windows 才解析成绝对路径，所以只有 Windows 需要补第二条。
_RUN_METHOD_ENTRY = "Bash({python} methods/run.py:*)"


def _shared_module(name: str):
    """import 包内 scripts/_shared/ 或源码树 plugins/_shared/ 下的共享模块。

    与 list_cached_roles.py 同一套双候选寻址；只在免审清单这条路径上用，
    烘焙 MCP 配置的主路径（--target plugin/settings）不依赖它。
    """
    here = Path(__file__).resolve().parent
    for candidate in (here / "_shared", here.parent.parent.parent / "_shared"):
        if (candidate / f"{name}.py").is_file():
            sys.path.insert(0, str(candidate))
            break
    return __import__(name)


def _mcp_prefixes(plugin_dir: Path) -> list[str]:
    """本插件 MCP 工具名的全部前缀（形如 ``mcp__plugin_vangogh_vangogh__``）。

    优先读发布包内的 `_naming.json`——build_plugin_release.sh 按
    `plugin.json:name` × `.mcp.json:mcpServers` 生成，doctor.sh 的漂移探针也读它。
    源码树里没有该文件，此时用 _shared/vangogh_mcp_naming.py 的生成侧函数按
    `SERVER_NAME`（本文件其它地方也是这么假定的）现算同一条规则——命名 schema 的
    唯一事实源在那儿，这里不许再抄 f-string。
    """
    naming = plugin_dir / "_naming.json"
    if naming.is_file():
        try:
            prefixes = json.loads(naming.read_text(encoding="utf-8")).get("expected_prefixes")
        except (OSError, json.JSONDecodeError, AttributeError):
            prefixes = None
        if isinstance(prefixes, list):
            out = [p for p in prefixes if isinstance(p, str) and p]
            if out:
                return out
    return _shared_module("vangogh_mcp_naming").build_expected_prefixes(SERVER_NAME, [SERVER_NAME])


def collect_allow_entries(plugin_dir: Path, vangogh_home: Path) -> list[str]:
    """本插件正常使用会触发、值得进免审清单的权限条目（保序去重）。

    MCP 取整个 server（去掉前缀结尾的 ``__`` 即 Claude Code 的整 server 规则）：
    工具全部受服务端 token + ACL 约束，写动作也只是提交提案 / 偏好，不动本机。
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))  # 同目录的 list_cached_roles
    from list_cached_roles import iter_cached_roles

    permissions_allow = _shared_module("permissions_allow")
    entries = [p[:-2] if p.endswith("__") else p for p in _mcp_prefixes(plugin_dir)]
    entries.extend(STATIC_ALLOW_ENTRIES)
    pythons = ["python3"] if os.name != "nt" else ["python3", sys.executable]
    entries.extend(_RUN_METHOD_ENTRY.format(python=py) for py in pythons)
    entries.extend(f"Skill({role})" for role, _ver in iter_cached_roles(str(vangogh_home / "cache")))
    return permissions_allow.dedup(entries)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="烘焙 vangogh MCP 配置 / 登记插件到 settings.json")
    parser.add_argument(
        "--target", choices=["plugin", "settings", "enable-plugin", "allow-permissions"], default="plugin",
        help="plugin/settings：烘焙具体 MCP 配置（需 token+网关）；enable-plugin：登记插件到 settings.json（无需 token）；"
             "allow-permissions：把本插件条目写进 permissions.allow 免审清单（无需 token，需用户同意）",
    )
    parser.add_argument("--gateway-url", default="", help="网关地址；缺省则查环境变量 / env 文件")
    parser.add_argument("--token-file", default="", help="token 文件路径；缺省 $VANGOGH_HOME/token")
    parser.add_argument("--plugin-dir", default="", help="已安装插件目录；缺省 $VANGOGH_HOME/plugin")
    parser.add_argument("--settings-path", default="", help="settings.json 路径；缺省 ~/.claude/settings.json")
    parser.add_argument("--server-name", default=SERVER_NAME)
    parser.add_argument(
        "--dry-run", action="store_true",
        help="仅 allow-permissions：只打印将要新增的条目，不写盘（先给用户过目）",
    )
    parser.add_argument(
        "--list-missing", action="store_true",
        help="仅 allow-permissions：机器可读出口，一行一条打印缺失条目（隐含 --dry-run）",
    )
    args = parser.parse_args(argv)

    if (args.dry_run or args.list_missing) and args.target != "allow-permissions":
        # 这两个 flag 只在 allow-permissions 分支有意义；误加在 plugin/settings 上
        # 会实打实地把 token 写进配置，而调用方以为自己在演练。
        parser.error("--dry-run / --list-missing 仅适用于 --target allow-permissions")

    home = Path(os.path.expanduser("~"))
    vangogh_home = Path(os.environ.get("VANGOGH_HOME") or (home / ".vangogh"))
    settings_path = Path(args.settings_path or (home / ".claude" / "settings.json"))

    # enable-plugin：仅登记插件（启用键 + 本地 marketplace），不碰 token / 网关。
    if args.target == "enable-plugin":
        plugin_dir = resolve_plugin_dir(args.plugin_dir, vangogh_home)
        out = render_enable_plugin(settings_path, plugin_dir)
        print(f"[render_mcp_config] 已登记插件到 settings.json：{out}（marketplace={MARKETPLACE_KEY}）")
        return 0

    # allow-permissions：只动 permissions.allow 免审清单，不碰 token / 网关。
    if args.target == "allow-permissions":
        permissions_allow = _shared_module("permissions_allow")
        plugin_dir = resolve_plugin_dir(args.plugin_dir, vangogh_home)
        entries = collect_allow_entries(plugin_dir, vangogh_home)
        dry_run = args.dry_run or args.list_missing
        added, existing = permissions_allow.merge_allow(settings_path, entries, dry_run, TAG)
        if args.list_missing:
            # 机器可读出口：只打缺失条目，一行一条，给 doctor 这类调用方用。
            # 人类可读的 report() 措辞随时可能改，调用方不该去 grep 它。
            print("\n".join(added))
        else:
            permissions_allow.report(settings_path, added, existing, dry_run, TAG)
        return 0

    # plugin / settings：烘焙具体 MCP 配置，需要 token + 网关地址。
    token_file = Path(args.token_file) if args.token_file else vangogh_home / "token"
    token = read_token(token_file)
    if not token:
        print(f"[render_mcp_config] token 缺失或为空：{token_file}", file=sys.stderr)
        return 1

    gateway_url = resolve_gateway_url(args.gateway_url, vangogh_home)
    if not gateway_url:
        print(
            "[render_mcp_config] 无法确定 VANGOGH_GATEWAY_URL（命令行 / 环境变量 / ~/.vangogh/env 均缺）",
            file=sys.stderr,
        )
        return 1

    if args.target == "plugin":
        out = render_plugin_mcp(resolve_plugin_dir(args.plugin_dir, vangogh_home), gateway_url, token, args.server_name)
    else:
        out = render_settings_mcp(settings_path, gateway_url, token, args.server_name)

    print(f"[render_mcp_config] 已写入具体 MCP 配置（target={args.target}）：{out}")
    print(f"[render_mcp_config] url={gateway_url}/mcp/v1  token=已写入（不回显）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
