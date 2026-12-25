# vangogh Claude Code 插件

公司数据分析团队内部 Claude Code 插件壳，详细设计见 [`../../../docs/PRD.md`](../../../docs/PRD.md)。

## 安装

将 [`INSTALL.md`](./INSTALL.md) 发送给 Claude Code agent，由 agent 按步骤完成安装（推荐）。桌面 App 与终端 CLI 走同一条流程，仅「重启」一步分叉。

手动安装的核心步骤：

1. 下载插件压缩包并解压到 `~/.vangogh/plugin`。
2. 用 Python3 将以下两项合并写入 `~/.claude/settings.json`（保留已有内容）：
   ```json
   {
     "extraKnownMarketplaces": {
       "vangogh-internal": {
         "source": { "source": "directory", "path": "/Users/<username>/.vangogh/plugin" }
       }
     },
     "enabledPlugins": {
       "vangogh@vangogh-internal": true
     }
   }
   ```
3. 创建 `~/.vangogh/env`，写入 `VANGOGH_GATEWAY_URL`，`chmod 600`；token 写进 `~/.vangogh/token`（600），不进任何配置文件。
4. 重启 Claude Code 会话。

## 环境变量

| 变量 | 必填 | 说明 |
|------|------|------|
| `VANGOGH_GATEWAY_URL` | 是 | MCP 网关基址，如 `https://vangogh-gateway.corp` |
| （token） | 是 | 不走环境变量：存在 `~/.vangogh/token`，`.mcp.json` 的 `headersHelper`（`scripts/mcp_headers.sh`）每次连接时现读；Claude Code 需 1.0.119+ |

## 用法

| 命令 | 作用 |
|------|------|
| `/vangogh:token-set <token>` | 写入 token（600），下一次连接自动生效 |
| `/vangogh:ask [--roles role1,role2] <question>` | 显式使用插件完成一次问答，可选限定本次角色范围 |
| `/vangogh:role-status` | 列出网关侧可用角色 + 本地缓存版本 |
| `/vangogh:prefs-tune` | 建立、梳理个人偏好，或从近期使用习惯里找出值得记的；`on` / `off` 开启或关闭个人偏好 |
| `/vangogh:prefs-edit` | 查看并按描述改写 `~/.vangogh/preferences.md` |
| `/vangogh:collect` | 显式触发 data-collector 反馈收集（与模型自驱采集等价的手动入口） |
| `/vangogh:update` | 检查并更新插件到最新发布版（`--check` 只看、`--rollback` 回上一版） |
| `/vangogh:doctor` | 自检安装、环境变量、token、网关和角色包链路 |
| `/vangogh:doctor --fix` | 自检并自动修复可修复的阻塞项 |

## 授权与免审

两处减少弹窗的设计，作用域不同，互补：

- **command 自带 `allowed-tools: Bash`**：`commands/*.md` 的正文是插件自带的固定 bash 脚本
  （trampoline + `python3` / `curl`），不是模型自由构造的命令，因此在 frontmatter 里直接声明，
  用户零配置就不会被 `/vangogh:doctor` 这类命令反复问一遍。作用域仅限该 command 内。
- **`permissions.allow` 免审清单**：MCP 工具调用与角色 skill 触发不归 command 管，只能写进
  用户的 `~/.claude/settings.json`。由 `scripts/render_mcp_config.py --target allow-permissions`
  幂等写入，**本端有哪些条目**见 `collect_allow_entries()`（MCP 只逐个放行只读工具和
  `submit_feedback`，不放行整个 server；旧版的整 server 规则由会话启动钩子调用
  `--target narrow-permissions` 自动换掉），**怎么安全地改 settings.json**
  沉在 `_shared/permissions_allow.py`（与运营 skill 的 `scripts/allow_permissions.py` 共用）。
  **这是扩权动作**，安装器不静默调用、`doctor --fix` 也不自动补写，必须由 agent 按
  [`INSTALL.md`](./INSTALL.md) 先 `--dry-run` 把条目列给用户、征得同意后才执行。
  `doctor` 的检查项消费 `--list-missing`（机器可读，一行一条）而不是 grep 人类措辞。

hooks（`hooks/session-start.sh`）由 Claude Code 直接执行，
不走权限系统，两边都不需要登记。

**会话启动时只注入一句话**（本机装有 vangogh、要查业务数据时先加载角色技能）。多数会话与取数无关，
所以取数偏好、导出明细命令、连接问题、偏好待合并 / 梳理提醒等都写进每个角色技能 `SKILL.md` 末尾的
「本机说明」段，用到角色时模型才会读到；清屏 / 压缩时只重新注入这一句，不联网也不写盘。
同步保持每次新开会话实时进行（网关正常时不到 1 秒），连不上时 3 秒内放弃并改用本机缓存
（`VANGOGH_CONNECT_TIMEOUT_SECONDS`、`VANGOGH_BOOT_BUDGET_SECONDS` 可调）。

安装包自带 `defaults/preferences.md`。首次执行 `bootstrap.sh`、SessionStart hook 或 `/vangogh:prefs-edit` 时，会自动复制为 `~/.vangogh/preferences.md`；已有个人偏好文件不会被覆盖。

首次安装写入 token 后，执行 `bash ~/.vangogh/plugin/scripts/bootstrap.sh` 即可预热所有角色包与 data-collector 缓存，第一次启动 Claude Code 时直接可用。
