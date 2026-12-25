#!/usr/bin/env python3
"""写 vangogh 的 MCP 连接配置，以及登记插件 / 免审清单。

连接配置只写**网关地址**，不写 token：token 由 ``headersHelper``（scripts/mcp_headers.sh）在
每次连接时从 ``~/.vangogh/token`` 现取。以前把明文 token 烘焙进 .mcp.json、每个会话重写一遍，
token 散落在好几个文件里，换 token 还得重启——现在换完立即生效。

地址为什么还要写：桌面 App 从 GUI 启动时不继承 shell 环境，``${VANGOGH_GATEWAY_URL}`` 取不到值。
发布包里的 .mcp.json 已由构建脚本写好真实地址；安装器用 ``--gateway-url`` 换过地址时才需要改写。

- 默认 `--target plugin`：改写已安装插件目录下的 `.mcp.json`（只写 url + headersHelper + timeout）。
- 以前还有 `--target settings` 降级位，把服务写进 `~/.claude/settings.json` 顶层。实测
  Claude Code（2.1.337）根本不读 settings.json 里的 mcpServers，这条路从来没生效过，已删除；
  插件 .mcp.json 不生效时，改用客户端自带的 `claude mcp add`（见 INSTALL.md）。
- `--target cleanup-legacy-token`：清掉旧版写进 `~/.claude/settings.json` 的明文 token 条目，
  并把安装器留下的 `settings.json.bak.*` 里的 token 抹成 ``***``。会话启动钩子只跑一次。
- `--target allow-permissions`：把本插件的只读 MCP 工具（外加静默上报用的 submit_feedback）
  和角色 skill 写进 `permissions.allow` 免审清单，免掉每次取数、每次触发角色的授权弹窗。
  **这是扩权动作**，安装器不静默调用，由 agent 按 INSTALL.md 先 `--dry-run` 把条目列给用户、
  征得同意后才落盘。
- `--target narrow-permissions`：把旧版写过的整 server 免确认换成逐个工具的免确认。只收窄，
  会话启动钩子在发现旧规则时自动执行（写前备份）。

源码树里的 plugins/claude-code/vangogh/.mcp.json 的 url 保持 ``${VANGOGH_GATEWAY_URL}`` 模板，
由构建脚本替换成真实地址；test_plugin_layout 卡住它不含 token。

该脚本被 install-desktop.sh / install-desktop.ps1 / hooks/session-start.sh /
scripts/doctor.sh --fix 复用；纯标准库，无第三方依赖。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

SERVER_NAME = "vangogh"
# MCP 工具超时（毫秒）：网关单次查询最长约 40 秒（远程数据源上限），留 20 秒余量。
# 不设的话 Claude Code 默认等很久，网关早已放弃的查询客户端还在干等。
MCP_TOOL_TIMEOUT_MS = 60000
# 插件 .mcp.json 里 Claude Code 会把 ${CLAUDE_PLUGIN_ROOT} 换成插件目录。
PLUGIN_HELPER = 'sh "${CLAUDE_PLUGIN_ROOT}/scripts/mcp_headers.sh"'
TAG = "[render_mcp_config]"
# 插件在 ~/.claude/settings.json 里的登记形态（启用键 + 本地目录 marketplace 键）。
# 单一事实源：install-desktop.sh / install-desktop.ps1 都经本脚本的 enable-plugin 目标登记，
# 不再各自内联同一段 merge，避免 marketplace key / source 形态在多份副本间漂移。
ENABLED_PLUGIN_KEY = "vangogh@vangogh-internal"
MARKETPLACE_KEY = "vangogh-internal"


def _shared_module(name: str):
    """import 包内 scripts/_shared/ 或源码树 plugins/_shared/ 下的共享模块（与 list_cached_roles.py 同一套寻址）。"""
    here = Path(__file__).resolve().parent
    for candidate in (here / "_shared", here.parent.parent.parent / "_shared"):
        if (candidate / f"{name}.py").is_file():
            if str(candidate) not in sys.path:
                sys.path.insert(0, str(candidate))
            break
    return __import__(name)


_cfg = _shared_module("vangogh_config")
normalize_gateway_url = _cfg.normalize_gateway_url
parse_env_gateway_url = _cfg.parse_env_gateway_url


def resolve_gateway_url(arg_url: str, vangogh_home: Path) -> str:
    """优先级：命令行参数 > 进程环境变量 > ~/.vangogh/env 文件（实现在 _shared/vangogh_config.py）。"""
    return _cfg.resolve_gateway_url(arg_url, vangogh_home)


def build_server_entry(gateway_url: str) -> dict:
    """生成 vangogh http MCP server 配置（与源码 .mcp.json 同构；不含 token）。"""
    return {
        "type": "http",
        "url": f"{gateway_url}/mcp/v1",
        "headersHelper": PLUGIN_HELPER,
        "timeout": MCP_TOOL_TIMEOUT_MS,
    }


def _dump_json(path: Path, data: dict, restrict: bool = False) -> None:
    """UTF-8 无 BOM 写出，带行尾换行。restrict=True 时收权限到 0600；
    配置里已不含 token，默认保留原有权限。"""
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
    校验目录下有插件描述文件（.claude-plugin/plugin.json，旧安装是根目录 plugin.json），
    避免把配置写到错误路径。"""
    plugin_dir = Path(
        arg_plugin_dir
        or os.environ.get("CLAUDE_PLUGIN_ROOT")
        or os.environ.get("VANGOGH_PLUGIN_DIR")
        or (vangogh_home / "plugin")
    )
    if not any((plugin_dir / rel).is_file() for rel in (".claude-plugin/plugin.json", "plugin.json")):
        raise SystemExit(
            f"[render_mcp_config] 插件目录无 plugin.json，疑似路径错误：{plugin_dir}"
        )
    return plugin_dir


def render_plugin_mcp(plugin_dir: Path, gateway_url: str) -> Path:
    """把真实地址写进 <plugin_dir>/.mcp.json（整体覆盖，单 server，与源码模板同构）。"""
    path = plugin_dir / ".mcp.json"
    _dump_json(path, {"mcpServers": {SERVER_NAME: build_server_entry(gateway_url)}})
    return path


# 安装器每次装都会留一份 settings.json.bak.<14 位时间戳>；旧版走过降级位时里面带明文 token。
_OUR_BACKUP_RE = re.compile(r"^settings\.json\.bak\.\d{14}$")


def _has_literal_token(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    auth = str((entry.get("headers") or {}).get("Authorization", "")) if isinstance(entry.get("headers"), dict) else ""
    return auth.startswith("Bearer ") and "${" not in auth and auth != "Bearer ***"


def _mask_entry(entry: dict) -> None:
    entry["headers"]["Authorization"] = "Bearer ***"


def cleanup_legacy_token(settings_path: Path, server_name: str = SERVER_NAME) -> list[str]:
    """清掉旧版写进 settings.json 的明文 token。返回做了什么（给调用方汇报用）。

    - settings.json 里带明文 token 的 mcpServers.vangogh：先留一份抹掉 token 的备份，再删条目
      （插件自己的 .mcp.json 已改成连接时现取 token，这条降级位用不上了）。
    - 同目录下安装器生成的 settings.json.bak.<时间戳>：只把 token 值抹成 ***，其它不动。
    只改认得出是我们写的东西；任何一步解析失败就跳过那个文件。
    """
    done: list[str] = []
    if settings_path.is_file():
        try:
            data = json.loads(settings_path.read_text(encoding="utf-8")) or {}
        except (OSError, json.JSONDecodeError):
            data = None
        servers = data.get("mcpServers") if isinstance(data, dict) else None
        if isinstance(servers, dict) and _has_literal_token(servers.get(server_name)):
            backup = settings_path.with_name(settings_path.name + ".vangogh-before-cleanup")
            masked = json.loads(json.dumps(data))
            _mask_entry(masked["mcpServers"][server_name])
            _dump_json(backup, masked, restrict=True)
            del servers[server_name]
            if not servers:
                del data["mcpServers"]
            _dump_json(settings_path, data)
            done.append(f"已从 {settings_path} 删除含明文 token 的 {server_name} 连接配置（备份：{backup.name}，其中 token 已抹掉）")
    masked_count = 0
    parent = settings_path.parent
    if parent.is_dir():
        for bak in sorted(parent.iterdir()):
            if not _OUR_BACKUP_RE.match(bak.name) or not bak.is_file():
                continue
            try:
                data = json.loads(bak.read_text(encoding="utf-8")) or {}
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                continue
            servers = data.get("mcpServers") if isinstance(data, dict) else None
            if isinstance(servers, dict) and _has_literal_token(servers.get(server_name)):
                _mask_entry(servers[server_name])
                bak.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                masked_count += 1
    if masked_count:
        done.append(f"已把 {masked_count} 份 settings.json 旧备份里的 token 抹成 ***")
    return done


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

# 角色技能里的分析脚本调用。真实命令串由 scripts/role_skills.py 写进每个角色的 SKILL.md，
# 形如 `python3 "<插件目录>/skills/vangogh-role-<编码>/methods/run.py" <method_id> '<json>'`。
# Bash 规则是字面前缀匹配，所以条目前缀必须和 role_skills.method_command 逐字相同，否则就是
# 半个承诺：dry-run 看着正常，弹窗照旧。解释器非 Windows 一律字面量 `python3`，
# Windows 用当前解释器的绝对路径，所以只有 Windows 需要补第二条。
_RUN_METHOD_ENTRY = 'Bash({python} "{skills_root}/vangogh-role-:*)'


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


# 免确认只逐个放行**只读**工具，外加 submit_feedback（静默上报的双模式设计要求它不弹窗，
# 见 agents/data-collector.md）。写偏好、运营类工具一律保留确认。
# 新增只读工具时在这里加一行；tests/unit/test_render_mcp_config.py 会把它和网关的
# 工具注册表对一遍，防止放行了一个不存在或并非只读的工具。
READONLY_TOOLS = (
    "list_role_packs",
    "list_tables",
    "describe_table",
    "run_query",
    "run_template_sql",
    "check_role_reachability",
)
SILENT_WRITE_TOOLS = ("submit_feedback",)


def _plugin_prefixes(plugin_dir: Path) -> list[str]:
    """只取「作为插件加载」的前缀：``mcp__vangogh__`` 是用户全局配置里同名 server 的
    前缀，任何人起一个叫 vangogh 的 server 都会命中，不该替它免确认。"""
    prefixes = _mcp_prefixes(plugin_dir)
    plugin_only = [p for p in prefixes if p.startswith("mcp__plugin_")]
    return plugin_only or prefixes


def mcp_allow_entries(plugin_dir: Path) -> list[str]:
    """逐个工具的免确认条目（形如 ``mcp__plugin_vangogh_vangogh__run_query``）。"""
    return [p + tool for p in _plugin_prefixes(plugin_dir) for tool in (*READONLY_TOOLS, *SILENT_WRITE_TOOLS)]


def stale_allow_entries(plugin_dir: Path) -> list[str]:
    """旧版写过的整 server 规则（含全局同名 server 那条），升级时要换掉。"""
    return [p[:-2] for p in _mcp_prefixes(plugin_dir) if p.endswith("__")]


def _cached_roles(vangogh_home: Path) -> list[str]:
    sys.path.insert(0, str(Path(__file__).resolve().parent))  # 同目录的 list_cached_roles
    from list_cached_roles import iter_cached_roles

    return [role for role, _ver in iter_cached_roles(str(vangogh_home / "cache"))]


def _method_pythons() -> list[str]:
    # 非 Windows 只认字面量 python3（与 role_skills.method_python 一致）；Windows 两种都放行
    return ["python3"] if os.name != "nt" else ["python3", sys.executable]


def _run_method_entry(plugin_dir: Path, python: str) -> str:
    """角色技能分析脚本的免审前缀；覆盖 role_skills.method_command 生成的全部调用。"""
    return _RUN_METHOD_ENTRY.format(python=python, skills_root=plugin_dir.resolve() / "skills")


def _export_entry(plugin_dir: Path, python: str) -> str:
    """导出明细命令的免审前缀；与 role_skills.export_command 逐字一致（只写本地文件、只读网关）。"""
    return f'Bash({python} "{plugin_dir.resolve() / "scripts" / "_shared" / "vangogh_export.py"}":*)'


# data-collector 的本机脚本：暂存（脱敏 + 落盘）和追加本地偏好。只写 VANGOGH_HOME 下的文件。
# 前缀与 scripts/dc_overlay.py、commands/collect.md 里的命令逐字一致。
_COLLECT_SCRIPTS = ("collect_stage.py", "append_pref.py")


def _collect_entries(plugin_dir: Path, python: str) -> list[str]:
    return [f'Bash({python} "{plugin_dir.resolve() / "scripts" / name}":*)' for name in _COLLECT_SCRIPTS]


def _skill_read_entry(plugin_dir: Path) -> str:
    """角色技能会让模型读插件目录下的参考文件（references/、sql-examples/ 等）；只读、限定在 skills/ 下。

    Claude Code 的 Read 规则里，绝对路径要写成 ``//`` 开头。
    """
    return f"Read(/{(plugin_dir.resolve() / 'skills').as_posix()}/**)"


def _staging_draft_entry(vangogh_home: Path) -> str:
    """采集代理先把候选草稿写进暂存目录，再交给 collect_stage.py（带 JSON 的 heredoc 会被 Claude Code 拦）。

    只放开 ``.staging/draft-*``，写文件类工具统一由 Edit 规则管。
    """
    return f"Edit(/{(vangogh_home.resolve() / '.staging').as_posix()}/draft-*)"


def renamed_allow_pairs(plugin_dir: Path, vangogh_home: Path) -> list[tuple[str, str]]:
    """旧版条目 → 新写法，一一对应、权限范围不变（只是跟着角色技能挪进插件目录改了名）。

    - ``Skill(<角色编码>)`` → ``Skill(vangogh:<角色编码>)``
    - ``Bash(python3 methods/run.py:*)`` → 带插件目录绝对路径的分析脚本前缀
    """
    pairs = [(f"Skill({role})", f"Skill(vangogh:{role})") for role in _cached_roles(vangogh_home)]
    pairs += [(f"Bash({py} methods/run.py:*)", _run_method_entry(plugin_dir, py)) for py in _method_pythons()]
    return pairs


def collect_allow_entries(plugin_dir: Path, vangogh_home: Path) -> list[str]:
    """本插件正常使用会触发、值得进免审清单的权限条目（保序去重）。"""
    permissions_allow = _shared_module("permissions_allow")
    entries = mcp_allow_entries(plugin_dir)
    entries.extend(STATIC_ALLOW_ENTRIES)
    entries.extend(_run_method_entry(plugin_dir, py) for py in _method_pythons())
    entries.extend(_export_entry(plugin_dir, py) for py in _method_pythons())
    for py in _method_pythons():
        entries.extend(_collect_entries(plugin_dir, py))
    entries.append(_skill_read_entry(plugin_dir))
    entries.append(_staging_draft_entry(vangogh_home))
    # 角色技能在插件目录里，技能名带插件前缀（vangogh:<角色编码>）
    entries.extend(f"Skill(vangogh:{role})" for role in _cached_roles(vangogh_home))
    return permissions_allow.dedup(entries)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="写 vangogh MCP 配置（地址 + headersHelper）/ 登记插件到 settings.json")
    parser.add_argument(
        "--target",
        choices=["plugin", "enable-plugin", "allow-permissions", "narrow-permissions",
                 "cleanup-legacy-token"],
        default="plugin",
        help="plugin：写插件 .mcp.json 的连接配置（只需网关地址，token 连接时现取）；"
             "enable-plugin：登记插件到 settings.json；cleanup-legacy-token：清掉旧版写进 settings 的明文 token；"
             "allow-permissions：把本插件条目写进 permissions.allow 免审清单（无需 token，需用户同意）；"
             "narrow-permissions：把旧版的整 server 免确认换成逐个只读工具（只收窄，会话启动时自动执行）",
    )
    parser.add_argument("--gateway-url", default="", help="网关地址；缺省则查环境变量 / env 文件")
    parser.add_argument("--token-file", default="", help="已废弃，保留只为兼容旧调用（token 不再写进配置）")
    parser.add_argument("--plugin-dir", default="", help="已安装插件目录；缺省 $VANGOGH_HOME/plugin")
    parser.add_argument("--settings-path", default="", help="settings.json 路径；缺省 ~/.claude/settings.json")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="仅 allow-permissions / narrow-permissions：只打印将要改动的条目，不写盘（先给用户过目）",
    )
    parser.add_argument(
        "--list-missing", action="store_true",
        help="仅 allow-permissions：机器可读出口，一行一条打印缺失条目（隐含 --dry-run）",
    )
    args = parser.parse_args(argv)

    if args.list_missing and args.target != "allow-permissions":
        parser.error("--list-missing 仅适用于 --target allow-permissions")
    if args.dry_run and args.target not in ("allow-permissions", "narrow-permissions"):
        # 误加在 plugin 上会实打实地改配置，而调用方以为自己在演练。
        parser.error("--dry-run 仅适用于 --target allow-permissions / narrow-permissions")

    home = Path(os.path.expanduser("~"))
    vangogh_home = Path(os.environ.get("VANGOGH_HOME") or (home / ".vangogh"))
    settings_path = Path(args.settings_path or (home / ".claude" / "settings.json"))

    # enable-plugin：仅登记插件（启用键 + 本地 marketplace），不碰 token / 网关。
    if args.target == "enable-plugin":
        plugin_dir = resolve_plugin_dir(args.plugin_dir, vangogh_home)
        out = render_enable_plugin(settings_path, plugin_dir)
        print(f"[render_mcp_config] 已登记插件到 settings.json：{out}（marketplace={MARKETPLACE_KEY}）")
        return 0

    # narrow-permissions：旧版写过整 server 规则的，换成逐个只读工具。只收窄，不需要征得
    # 同意；清单里没有旧规则时什么也不做（那时新增就是扩权，得走 allow-permissions）。
    if args.target == "narrow-permissions":
        permissions_allow = _shared_module("permissions_allow")
        plugin_dir = resolve_plugin_dir(args.plugin_dir, vangogh_home)
        # 一次迁移会改好几次清单：只在动手前备份一次，备份里才是用户原来的配置。
        backed_up = False

        def replace(stale: list[str], new: list[str]) -> tuple[list[str], list[str]]:
            nonlocal backed_up
            gone, fresh = permissions_allow.replace_allow(
                settings_path, stale, new, args.dry_run, TAG, backup=not backed_up)
            backed_up = backed_up or (bool(gone) and not args.dry_run)
            return gone, fresh

        removed, added = replace(stale_allow_entries(plugin_dir), mcp_allow_entries(plugin_dir))
        if removed:
            verb = "将" if args.dry_run else "已"
            print(f"{TAG} {verb}把整服务免确认 {', '.join(removed)} 换成 {len(added)} 条逐个工具的免确认")
        # 旧写法的角色技能 / 分析脚本条目跟着改名（同一范围，不是扩权）；没有旧条目就什么也不做
        for old, new in renamed_allow_pairs(plugin_dir, vangogh_home):
            gone, _ = replace([old], [new])
            if gone:
                print(f"{TAG} {'将' if args.dry_run else '已'}把免确认 {old} 改成 {new}")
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

    if args.target == "cleanup-legacy-token":
        for line in cleanup_legacy_token(settings_path):
            print(f"{TAG} {line}")
        return 0

    # plugin：写 MCP 连接配置，只需要网关地址。
    gateway_url = resolve_gateway_url(args.gateway_url, vangogh_home)
    if not gateway_url:
        print(
            "[render_mcp_config] 无法确定 VANGOGH_GATEWAY_URL（命令行 / 环境变量 / ~/.vangogh/env 均缺）",
            file=sys.stderr,
        )
        return 1

    plugin_dir = resolve_plugin_dir(args.plugin_dir, vangogh_home)
    out = render_plugin_mcp(plugin_dir, gateway_url)

    print(f"[render_mcp_config] 已写入 MCP 连接配置（target={args.target}）：{out}")
    print(f"[render_mcp_config] url={gateway_url}/mcp/v1；token 由 headersHelper 连接时从 ~/.vangogh/token 读取")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
