# vangogh 客户端插件与运营 Skill

本目录按客户端适配拆分插件壳。运营后台 skill 源码在仓库根的 `skills/` 目录，
但发布与安装流程与插件保持一致，统一从这里入口。

| 目录 | 目标 | 说明 |
|------|------|------|
| `claude-code/vangogh/` | Claude Code 客户端插件 | 保留 slash commands、Claude hooks、`.claude-plugin/marketplace.json` 与现有安装流程。 |
| `codex/vangogh/` | Codex 客户端插件 | 通过本地 marketplace 安装，已验收 macOS CLI 和桌面。 |
| `../skills/vangogh-operate/` | Claude Code 运营 Skill | 管理端 admin REST 操作助手（提案审核 / 资料萃取）；与客户端插件解耦，可单独安装。 |

> openclaw 插件已在 0.2.0 移除；原实现可在 git 历史（0.1.0）中查到。

## 发布包

```bash
./scripts/build_plugin_release.sh claude-code
./scripts/build_plugin_release.sh codex
./scripts/build_plugin_release.sh skill-vangogh-operate
./scripts/build_plugin_release.sh all
./scripts/build_plugin_release.sh all v1.2.0
```

- `all` 会同时打 Claude Code、Codex 两个插件包和运营 Skill 包：两套插件共用 `plugins/_shared`，要一起发布。
- Codex 包输出到 `static/download/codex-plugin/`。
- Claude Code 包输出到 `static/download/claude-plugin/`。
- vangogh-operate skill 包输出到 `static/download/skill-vangogh-operate/`。
- 打包时会读取 `[server] gateway_url`，并在输出目录生成已替换真实网关地址的安装说明；源码目录中的安装文档仍保留 `<gateway_url>` 模板。
- `tar.gz` 是构建产物，已被 `.gitignore` 忽略；生产环境或 CI/CD 需要从源码现打包后发布。
- Skill 包的版本号从 `skills/vangogh-operate/VERSION` 第一行读取（纯文本），插件包从 `plugin.json` 读取。

## 安装入口

- Codex 安装见 `codex/vangogh/INSTALL.md`。
- Claude Code（桌面 App 与终端 CLI 通用）：见 `claude-code/vangogh/INSTALL.md`（统一安装入口，一键安装器把真实网关地址写进 .mcp.json，token 由 headersHelper 连接时现读 ~/.vangogh/token、不写进配置，不依赖 shell 环境；仅「重启」一步按客户端分叉）。
- vangogh-operate Skill：见 `../skills/vangogh-operate/SKILL_INSTALL.md`。
