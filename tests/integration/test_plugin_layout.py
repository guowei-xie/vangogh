"""claude-code 端 plugin layout 回归测试。

核心保证（针对 0.1.0 回归）：
- claude-code 端必须在 plugin 根目录提供 `.mcp.json`，否则 Claude Code 不会注册
  vangogh MCP server，data-collector 飞轮链路整体失效。
- claude-code 端 plugin.json 不允许出现废弃的 `mcpServerConfig` 字段。
- 各端 plugin.json 必须是 strict semver；版本不与仓库根 `pyproject.toml` 绑定
  （pyproject.toml 版本属于服务端 / SDK，与客户端插件解耦）。允许 pre-release 标签。
- claude-code 端 hooks 命令必须使用 `${CLAUDE_PLUGIN_ROOT}` 作为路径变量
  （Claude Code 官方约定）。误用 `${PLUGIN_DIR}` 会导致变量不被展开、hook 静默失败、
  data-collector 整条飞轮链路在用户无感知的前提下失效。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGINS_ROOT = REPO_ROOT / "plugins"
SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\."
    r"(0|[1-9]\d*)\."
    r"(0|[1-9]\d*)"
    r"(?:-(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\."
    r"(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


def test_claude_code_plugin_has_mcp_json_at_root():
    plugin_dir = PLUGINS_ROOT / "claude-code" / "vangogh"
    mcp_json = plugin_dir / ".mcp.json"
    assert mcp_json.is_file(), (
        f"{mcp_json} 必须存在，Claude Code 仅识别 plugin 根目录下的 .mcp.json"
    )
    data = json.loads(mcp_json.read_text(encoding="utf-8"))
    assert "mcpServers" in data and "vangogh" in data["mcpServers"], (
        ".mcp.json 必须声明 vangogh mcpServer"
    )


def test_claude_code_plugin_json_has_no_deprecated_fields():
    plugin_json = PLUGINS_ROOT / "claude-code" / "vangogh" / ".claude-plugin" / "plugin.json"
    data = json.loads(plugin_json.read_text(encoding="utf-8"))
    assert "mcpServerConfig" not in data, (
        "plugin.json 中的 `mcpServerConfig` 是非约定字段（0.1.0 历史遗留），"
        "Claude Code 不识别。改用 plugin 根目录的 .mcp.json。"
    )


_CLAUDE_CODE_PLUGIN = PLUGINS_ROOT / "claude-code" / "vangogh"

# Claude Code plugin.json 官方允许的顶层键（plugins-reference）。commandsDir /
# skillsDir / configSchema / mcpServerConfig 等都不在其列：`claude plugin validate`
# 判为非法 manifest，CC 部分加载——hooks 段被丢弃（Hooks 0）、SessionStart 不跑、
# data-collector 不下发，整条飞轮链路静默失效。
_ALLOWED_PLUGIN_JSON_KEYS = {
    "name", "displayName", "version", "description", "author", "homepage",
    "repository", "license", "keywords", "category",
    "commands", "agents", "skills", "hooks", "mcpServers", "lspServers",
    "outputStyles", "experimental", "userConfig", "channels", "dependencies",
}


def _load_claude_code_hooks() -> dict:
    """加载 claude-code 端实际生效的 hooks 配置。

    实测（CC 2.1.x）：plugin.json 里的 **inline hooks 即使结构合法，`claude plugin
    details` 也报 Hooks 0、运行时不注册**。参考 ralph-loop 等官方插件，hooks 必须放进
    独立的 `hooks/hooks.json`（plugin 根自动发现），才会被 CC 注册。
    """
    hooks_json = _CLAUDE_CODE_PLUGIN / "hooks" / "hooks.json"
    assert hooks_json.is_file(), (
        f"{hooks_json} 必须存在：CC 不注册 plugin.json 的 inline hooks，"
        "必须用独立的 hooks/hooks.json（参考 ralph-loop / security-guidance）。"
    )
    return json.loads(hooks_json.read_text(encoding="utf-8")).get("hooks", {})


def test_claude_code_plugin_json_only_uses_recognized_keys():
    """plugin.json 顶层不得出现 Claude Code 不识别的键（否则 manifest 非法、CC 部分加载）。"""
    plugin_json = _CLAUDE_CODE_PLUGIN / ".claude-plugin" / "plugin.json"
    data = json.loads(plugin_json.read_text(encoding="utf-8"))
    unknown = sorted(set(data) - _ALLOWED_PLUGIN_JSON_KEYS)
    assert not unknown, (
        f"plugin.json 含 Claude Code 不识别的顶层键 {unknown}；"
        "commands/skills 目录默认自动发现，无需 commandsDir/skillsDir；"
        "运行参数文档放 INSTALL.md，删除 configSchema。"
    )


def test_claude_code_hooks_are_file_based_not_inline():
    """hooks 必须落在 hooks/hooks.json，而非 plugin.json inline（inline 在 CC 2.1.x 不注册）。"""
    plugin_json = _CLAUDE_CODE_PLUGIN / ".claude-plugin" / "plugin.json"
    data = json.loads(plugin_json.read_text(encoding="utf-8"))
    assert "hooks" not in data or isinstance(data["hooks"], str), (
        "plugin.json 不应内联 hooks 对象；省略 hooks 字段（自动发现 hooks/hooks.json）"
        "或写成指向该文件的字符串路径。"
    )
    assert (_CLAUDE_CODE_PLUGIN / "hooks" / "hooks.json").is_file(), "缺 hooks/hooks.json"


def test_claude_code_plugin_hooks_use_claude_plugin_root():
    """hooks/hooks.json 中所有 hook 命令必须使用 ${CLAUDE_PLUGIN_ROOT}。

    Claude Code 只展开 ${CLAUDE_PLUGIN_ROOT} 作为 plugin 根目录变量。
    历史上误用 ${PLUGIN_DIR}（无展开，被当字面量传给 shell）会导致 hook
    命令报 "no such file or directory" 并静默失败——主流程无感知，
    但 hook 全部失效（现在只剩 SessionStart：角色注入、偏好同步、自动更新都挂在它上面）。
    """
    hooks = _load_claude_code_hooks()
    assert hooks, "hooks/hooks.json 必须声明 hooks 段"

    forbidden = re.compile(r"\$\{?PLUGIN_DIR\}?")
    required = "${CLAUDE_PLUGIN_ROOT}"
    offenders: list[str] = []
    # 两层结构：event → [{matcher?, hooks:[{type,command}]}]。命令在内层 hooks[].command。
    for event, entries in hooks.items():
        for idx, entry in enumerate(entries):
            inner_list = entry.get("hooks", [])
            assert isinstance(inner_list, list) and inner_list, (
                f"hooks.{event}[{idx}] 缺内层 hooks:[…] 包裹（CC 会判为 Invalid input）"
            )
            for jdx, inner in enumerate(inner_list):
                cmd = inner.get("command", "")
                if forbidden.search(cmd):
                    offenders.append(
                        f"hooks.{event}[{idx}].hooks[{jdx}].command 使用了 ${{PLUGIN_DIR}}（Claude Code 不识别）：{cmd}"
                    )
                if "/" in cmd and required not in cmd:
                    offenders.append(
                        f"hooks.{event}[{idx}].hooks[{jdx}].command 未以 ${{CLAUDE_PLUGIN_ROOT}} 开头：{cmd}"
                    )
    assert not offenders, "\n".join(offenders)


def test_claude_code_desktop_files_present():
    """桌面端专属交付物必须随 claude-code 包发布：安装文档 + 双平台安装器 + MCP 烘焙器。

    缺任一个，桌面 App（GUI 启动无 shell 环境）就装不起来或 MCP 注册失败。
    """
    required = [
        "INSTALL.md",
        "scripts/install-desktop.sh",
        "scripts/install-desktop.ps1",
        "scripts/render_mcp_config.py",
    ]
    missing = [rel for rel in required if not (_CLAUDE_CODE_PLUGIN / rel).is_file()]
    assert not missing, f"claude-code 桌面端交付物缺失：{missing}"


def test_claude_code_source_mcp_json_stays_template():
    """源码树 .mcp.json：地址保持 ${VAR} 模板（构建时替换成真实地址），token 由 headersHelper 现取。

    配置里绝不能出现 token（以前把明文 token 写进 .mcp.json，每个会话重写一遍，
    还留在 settings.json 的备份里）。headersHelper 每次连接运行 scripts/mcp_headers.sh 读
    ~/.vangogh/token；Claude Code 会剥掉 helper 环境里名字含 TOKEN 的变量，所以只能读文件。
    """
    mcp = json.loads((_CLAUDE_CODE_PLUGIN / ".mcp.json").read_text(encoding="utf-8"))
    server = mcp["mcpServers"]["vangogh"]
    assert server["url"] == "${VANGOGH_GATEWAY_URL}/mcp/v1", (
        "源码 .mcp.json 的 url 必须保持 ${VANGOGH_GATEWAY_URL} 模板"
    )
    assert "headers" not in server, "token 不许写进 .mcp.json：改用 headersHelper"
    assert server["headersHelper"] == 'sh "${CLAUDE_PLUGIN_ROOT}/scripts/mcp_headers.sh"'
    assert (_CLAUDE_CODE_PLUGIN / "scripts" / "mcp_headers.sh").is_file()
    assert isinstance(server.get("timeout"), int) and server["timeout"] >= 45000, (
        "要给 MCP 工具设超时，且大于服务端最长约 40 秒的查询时限"
    )


def test_claude_code_manifest_only_under_claude_plugin_dir():
    """描述文件的真源只在 .claude-plugin/；根目录那份由构建生成（给旧版更新器），源码树里不许有。"""
    assert (_CLAUDE_CODE_PLUGIN / ".claude-plugin" / "plugin.json").is_file()
    assert not (_CLAUDE_CODE_PLUGIN / "plugin.json").exists()


def test_plugin_versions_are_strict_semver():
    candidates = {
        "claude-code": PLUGINS_ROOT / "claude-code" / "vangogh" / ".claude-plugin" / "plugin.json",
        "codex": PLUGINS_ROOT / "codex" / "vangogh" / ".codex-plugin" / "plugin.json",
    }
    versions = {}
    for name, path in candidates.items():
        if not path.is_file():
            continue
        versions[name] = json.loads(path.read_text(encoding="utf-8")).get("version")
    assert versions, "未发现任何端的 plugin.json"
    for name, v in versions.items():
        assert isinstance(v, str) and SEMVER_RE.fullmatch(v), (
            f"{name} plugin.json version={v} 不是 strict semver"
        )


# 哪些端的 command 必须声明 allowed-tools。显式列表而不是「只扫 claude-code」——
# 省略一个端会变成不可见的漏洞：新增端或某端改变态度时没有任何东西提醒加宽门禁。
_ALLOWED_TOOLS_REQUIRED = {
    "claude-code": True,
}


def _frontmatter(path: Path) -> str:
    m = re.match(r"---\n(.*?)\n---\n", path.read_text(encoding="utf-8"), re.S)
    assert m, f"{path.name} 缺 frontmatter 或未闭合"
    return m.group(1)


def test_allowed_tools_table_covers_every_channel_with_commands() -> None:
    """有 commands/ 的端都得在表里表态——新增端时这条会先失败。"""
    channels = {
        d.parent.parent.name
        for d in PLUGINS_ROOT.glob("*/vangogh/commands")
        if d.is_dir()
    }
    assert channels == set(_ALLOWED_TOOLS_REQUIRED), (
        f"有 commands/ 的端与 _ALLOWED_TOOLS_REQUIRED 不一致：{channels} vs {set(_ALLOWED_TOOLS_REQUIRED)}"
    )


def test_commands_declare_allowed_tools() -> None:
    """要求声明的端，每个 command 都必须在 frontmatter 里写 allowed-tools。

    command 正文是插件自带的固定 bash 脚本（trampoline + python3/curl），不是模型自由
    构造的命令；不声明的话用户每跑一次 /vangogh:doctor 之类都要点一遍授权确认——
    业务用户面对连续弹窗容易疲劳点同意或误点拒绝。新增 command 时漏掉这行不会报错，
    只会安静地把弹窗加回来，所以在这里设门禁。
    """
    for channel, required in _ALLOWED_TOOLS_REQUIRED.items():
        if not required:
            continue
        files = sorted((PLUGINS_ROOT / channel / "vangogh" / "commands").glob("*.md"))
        assert files, f"{channel} 未找到任何 command"
        for path in files:
            assert re.search(r"^allowed-tools:", _frontmatter(path), re.M), (
                f"{channel}/{path.name} 缺 allowed-tools —— 该命令会对用户重复弹授权确认"
            )
