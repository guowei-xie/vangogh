# vangogh 客户端插件安装说明（统一入口 · 桌面 App 与 CLI 通用）

本文档是 `vangogh` 客户端插件的**唯一安装入口**，直接发给 Claude Code，让 AI agent 按步骤在用户本机完成安装与自检。
桌面 App（从 Dock / 开始菜单的图标启动）和终端 CLI（终端里运行 `claude`）**走同一条安装流程**，仅最后「重启」一步按客户端分叉。

> **给执行本文档的 agent**：你用 Bash 工具全程执行安装命令，**不要让用户去终端里敲任何命令**。
> 用户只需要做四件事：(1) 在聊天里**提供 token**；(2) 决定是否把本插件加入**免审清单**（见下文同名小节）；
> (3) 按自己客户端的方式**重启 Claude Code**；(4) 在聊天里运行 `/vangogh:doctor`。其余全部由你执行。

## Agent 执行约束

- 不要提交、上传、打印用户的 token（任何输出都不得回显 token 内容）。
- 不要改动服务端代码或数据库配置；本任务只处理客户端插件安装。
- 修改 `~/.claude/settings.json` 前先备份，并只做最小增量合并，保留与 vangogh 无关的项（安装器已内置此行为）。
- 完成后必须让用户**完整重启 Claude Code**，再运行 `/vangogh:doctor`，把失败项原样反馈给用户。
- **未经用户明确同意，不得修改 `~/.claude/settings.json` 的 `permissions`**：免审清单是扩权动作，
  必须先 `--dry-run` 把条目原样列给用户看，等到用户回复同意再写；用户不同意就跳过，安装照样算成功。

## 前置确认（先完成，再执行安装）

### 确认 1：网关可达

本发布包已内置 MCP 网关地址：`<gateway_url>`。先确认可达：

```bash
curl -fsS --max-time 5 "<gateway_url>/healthz"
```

不可达则停止安装，让用户或维护方确认网络 / VPN / 域名 / 发布配置。

### 确认 2：token

让用户在当前聊天中回复 token 字符串；收到后由安装命令直接写入文件，**任何输出都不得回显 token**。

> 安全提醒：token 出现在聊天记录中有泄露风险，装完建议用户在服务端将该 token 轮换失效。

**等用户回复 token 后，再继续。**

### 确认 3（仅 Windows）：Git for Windows

插件 hooks 是 `.sh`，Windows 桌面 App 以 `bash` 运行 hook。**必须先装 Git for Windows**（图形安装，无需命令行），
并把 `C:\Program Files\Git\bin` 加进用户 PATH，否则 SessionStart 静默失效、角色与 data-collector 不下发。
agent 可先检查：

```powershell
where.exe bash   # 找不到则提示用户先装 Git for Windows，再继续
```

---

## 安装（一条命令，两端通用，由 agent 执行）

安装器会自动完成 7 步：校验网关 → 写 token（600）→ 下载解压插件并完整性检查 → 写 `~/.vangogh/env` →
合并 `settings.json`（启用插件 + 登记本地 marketplace，改前自动备份）→ 把真实网关地址写进 `.mcp.json` → 预热角色包缓存。

token 只存在 `~/.vangogh/token`（权限 600），**不写进任何配置文件**：`.mcp.json` 里配的是 `headersHelper`，
Claude Code 每次连接 MCP 时运行 `scripts/mcp_headers.sh` 现读 token。所以换 token 不用重启。
需要 Claude Code **1.0.119 或更新**（安装器会检查版本，过旧时提示升级）。安装包下载后会校验 sha256，不符即停止安装。

### macOS / Linux

```bash
curl -fsSL "<gateway_url>/download/claude-plugin/install-desktop.sh" -o /tmp/install-desktop.sh
bash /tmp/install-desktop.sh "<用户的 token>"
```

可选参数：`--gateway-url <url>` 覆盖内置地址；`--fresh` 清掉 Claude Code 版的旧安装后重装。

`--fresh` **会删**：`~/.vangogh/plugin`、`plugin.prev`（上一版备份）、`.staging/`（待更新包与未上报的反馈暂存）、`env`、
`cache/` 里除 `codex/` 以外的内容（角色包缓存，重装时重新拉取）。
**保留**：`token`、个人偏好（`preferences*`）、Codex 版的东西（`codex/`、`cache/codex/`）。
token 会先确认拿得到再删任何东西，所以不会出现「删完了才发现没 token」。

### Windows

经 Claude Code 的 Bash 工具执行时（Windows 上那是 Git Bash）用这一组，不要把下面 PowerShell 那组直接贴进 Bash：
`$env:TEMP` 在 Bash 里会被展开成错误的路径。

```bash
curl -fsSL "<gateway_url>/download/claude-plugin/install-desktop.ps1" -o "$TEMP/install-desktop.ps1"
powershell -NoProfile -ExecutionPolicy Bypass -File "$(cygpath -w "$TEMP/install-desktop.ps1")" -Token "<用户的 token>"
```

用户自己在 PowerShell 窗口里执行时用这一组：

```powershell
Invoke-WebRequest -UseBasicParsing -Uri "<gateway_url>/download/claude-plugin/install-desktop.ps1" -OutFile "$env:TEMP\install-desktop.ps1"
powershell -ExecutionPolicy Bypass -File "$env:TEMP\install-desktop.ps1" -Token "<用户的 token>"
```

可选参数：`-GatewayUrl <url>`；`-Fresh`（删什么、留什么同上）。脚本额外处理 Windows 细节（UTF-8 无 BOM 写文件、`icacls` 收紧 token 权限、经 Git Bash 跑 bootstrap）。`.mcp.json` 写的是具体地址，**不需要 `setx VANGOGH_*`**。

> 安装器内置的「下载 / settings 合并 / 写 token / 写 MCP 地址 / bootstrap」对桌面和 CLI **完全相同**，
> 手工升级也是重跑同一条命令（覆盖式重装）。
>
> 旧版客户端曾把明文 token 写进 `~/.claude/settings.json` 和它的备份：安装器（以及更新后的首次会话）会删掉
> 那个连接条目（删前留一份抹掉 token 的备份 `settings.json.vangogh-before-cleanup`），并把我们留下的
> `settings.json.bak.*` 里的 token 抹成 `***`。

---

## 减少重复授权：加入免审清单（装完即问 · 需用户同意）

不加的话，用户往后**每一次取数、每一次触发角色**都要点一遍授权确认——业务用户面对连续弹窗
容易疲劳点同意或误点拒绝，表现成「插件装好了却用不了」。插件自带命令（`/vangogh:doctor` 等）
已在发布侧声明过 `allowed-tools`，不需要用户配置；**MCP 工具与角色 skill 管不到，只能写进用户的
免审清单**。

### 第 1 步：先 dry-run，把条目原样贴给用户看

```bash
python3 ~/.vangogh/plugin/scripts/render_mcp_config.py --target allow-permissions --dry-run
```

该命令只打印将要新增的条目，**不写任何文件**。把输出原样贴给用户，并解释清楚：

- 这些条目写进 `~/.claude/settings.json` 的 `permissions.allow`，作用是让 vangogh 的
  **只读** MCP 工具（看角色、看表、看字段、查询、按模板查询、可达性检查）与角色 skill 触发
  不再逐次弹确认。另有一条 `submit_feedback`：反馈采集是脱敏后静默上报的设计，需要它不弹窗。
  配套有两个只写 `~/.vangogh` 的本机脚本（反馈脱敏暂存 `collect_stage.py`、追加本地偏好
  `append_pref.py`）、往 `~/.vangogh/.staging/` 写采集草稿（只限 `draft-*`，脚本读完即删），
  以及读取插件目录下角色技能参考文件的权限。
  写服务端偏好、运营类工具不在清单里，调用时仍会确认。
- 免的只是**本机的操作确认**：工具能查什么表、能取什么数，仍然由服务端的 token + 数据权限（ACL）
  说了算，免审清单不会放宽任何一条数据权限。
- 其它插件、其它命令的授权行为完全不受影响；脚本只**追加**缺失条目，不会删改用户已有的任何规则
  （写盘前还会自动备份成 `settings.json.bak.<时间戳>`）。
- 随时可以反悔：手工编辑 `~/.claude/settings.json`，把 `permissions.allow` 里对应条目删掉即可。

### 第 2 步：用户明确回复同意后，再去掉 `--dry-run` 执行

```bash
python3 ~/.vangogh/plugin/scripts/render_mcp_config.py --target allow-permissions
```

**用户没有明确同意就不要执行这一步**；用户拒绝时跳过即可，安装与验收照样算通过，
只是往后每次调用会弹确认。

**Windows 上不要用 `python3`**：它通常是应用商店的占位程序，运行后没有任何输出就退出。两步都改用 `py -3`
（Git Bash 和 PowerShell 里写法相同），第 2 步去掉 `--dry-run`：

```bash
py -3 "$HOME/.vangogh/plugin/scripts/render_mcp_config.py" --target allow-permissions --dry-run
```

没有 `py` 时换成 `python`。

免审清单和插件本身一样，要**重启**才生效——所以这一步放在下一节的重启之前，
两件事合用同一次重启。用户当时不在、或想先看看效果再决定，就跳过：验收通过后
任何时候重跑这两条命令都行，只是那时需要再重启一次会话。

> 后续角色包有增减时（`/vangogh:role-status` 看得到新角色），重跑同一条命令即可补上新角色的条目；
> 命令是幂等的，已有条目不会重复写入。
> `/vangogh:doctor` 会检查免审清单是否完整，但**不会**自动补写——扩权始终需要用户点头。

---

## 重启 Claude Code（必做 · 唯一按客户端分叉的一步）

> ⚠️ 安装/升级后，hooks、MCP server、commands **不会在当前会话生效**，必须**完整重启**。
> `.mcp.json` 里是具体地址，token 连接时现取，所以**与 shell 环境、是否 source env 完全无关**。

**agent 提示**：安装器末尾的收尾文案是按桌面 App 写的；请**以本节为准**选择对应分叉。若不确定用户用的是哪个客户端，先问一句——业务用户通常是桌面 App。

### A. 桌面 App（从图标 / Dock / 开始菜单启动 —— 业务用户默认走这条）

**完全退出 App 再重新打开**：

- macOS：`Cmd-Q` 整体退出（不是关窗口），再从 Dock / 启动台重新打开。
- Windows：从托盘 / 任务管理器确保进程退出，再重新打开。

**全程不需要终端命令。**

### B. 终端 CLI（在终端里运行 `claude`）

完整退出当前 `claude`，然后在**任意终端**重新启动（无需先 `source env`）：

```bash
claude
```

> 不要用 `/reload-plugins` 代替重启：它至多重连 MCP，**不会**重新注册 hooks（SessionStart），data-collector 不会下发、角色包不会刷新。

---

## 自检与验收

重启后在 Claude Code 里运行：

```text
/vangogh:doctor
/vangogh:role-status
```

### 判读要点

- `/mcp` 里 `vangogh` 的 URL 应是真实 `<gateway_url>/mcp/v1`、Auth ✓。
  **若仍是字面量 `${VANGOGH_GATEWAY_URL}/mcp/v1`** → `.mcp.json` 地址没写成具体值；运行 `/vangogh:doctor --fix` 重写，或重跑安装命令，再重启。
  Auth ✗ 或反复要求登录 → 多半是 token 文件缺失或格式不对：`/vangogh:doctor` 会单独检查 headersHelper 能否读到 token。
- `claude plugin details vangogh` 应显示 **Hooks 1**（SessionStart）。Hooks 0 → 插件包是旧的非法 manifest，重装最新版。
- `/vangogh:doctor` 阻塞项全部 OK：token 600、`VANGOGH_GATEWAY_URL` 已设、网关 `/healthz` 可达、`list_role_packs` 成功、`.staging/` 可写。

## 常见故障

| 现象 | 处置 |
|------|------|
| `/mcp` URL 是 `${...}` 字面量 / `vangogh MCP 未就绪` | `.mcp.json` 地址不是具体值：`/vangogh:doctor --fix` 或重跑安装命令，再重启 |
| `/mcp` 显示 Auth ✗ / headersHelper 报错 | token 文件缺失或含非法字符：`/vangogh:token-set <token>`；Claude Code 低于 1.0.119 时先升级 |
| `claude plugin details` Hooks 0 | 插件 manifest 非法/旧：重装最新版 |
| Windows 角色 / data-collector 不下发 | 缺 Git Bash：装 Git for Windows，把 `C:\Program Files\Git\bin` 加进 PATH，重跑安装命令 |
| `token 未配置` | 重跑安装命令并传入 token，或 `/vangogh:token-set <token>` |
| `list_role_packs 调用失败` | 检查 token 是否有效、用户是否绑定角色包 |
| `gateway 不可达` | 检查 `<gateway_url>`、网络 / VPN、服务端 `/healthz` |
| 个别桌面构建仍忽略插件 `.mcp.json` | 降级：用客户端自带命令登记到用户级（token 仍由 helper 连接时现取，不写进配置）：`python3 -c 'import json,os;print(json.dumps({"type":"http","url":"<网关地址>/mcp/v1","headersHelper":"sh \""+os.path.expanduser("~/.vangogh/plugin/scripts/mcp_headers.sh")+"\"","timeout":60000}))' \| claude mcp add-json --scope user vangogh -`，重启 App。不要写进 `~/.claude/settings.json`：实测 Claude Code 不读那里的 `mcpServers` |

## 换 token / 升级

- **换 token**：`/vangogh:token-set <new>`，下一次 MCP 连接自动换用新 token，不用重启。
- **升级插件**：**自动更新**——新开会话时检测到新版本就在后面静默下载、校验 sha256，**下一次新开会话时换上**，
  全程不提示、不打断当前会话。换上的那次会话里 hooks 与 MCP 配置仍是启动时读入的旧版，再下一次启动才完全是新版。
  版本落后时用到取数工具，AI 会提示有新版本。想立刻拿到新版就执行 `/vangogh:update`（`--check` 只看不装，
  `--rollback` 回上一版；回滚过的版本自动更新会跳过，直到服务端发了更新的版本），手动更新后需完全重启客户端。
  自动更新只走 https 网关。
- **关掉自动更新**：在 `~/.vangogh/env` 里加 `export VANGOGH_AUTO_UPDATE=0`（`/vangogh:update` 仍可手动更新）。

## 可用命令

| 命令 | 作用 |
|------|------|
| `/vangogh:token-set <token>` | 写入本机 token（600）；下一次连接自动生效，不用重启 |
| `/vangogh:ask [--roles role1,role2] <question>` | 显式用插件完成一次问答 |
| `/vangogh:role-status` | 列出网关侧可用角色 + 本地缓存版本 |
| `/vangogh:prefs-tune` | 建立、梳理个人偏好；`on` / `off` 开启或关闭 |
| `/vangogh:prefs-edit` | 查看并按描述改写个人偏好 |
| `/vangogh:doctor` / `doctor --fix` | 自检客户端安装、环境、token、网关、角色包；`--fix` 可重写 MCP 配置 |

## 交付给用户的结果

完成后回复用户：

1. settings.json 已注册本地目录 marketplace（`vangogh-internal`）并启用插件。
2. `.mcp.json` 地址为具体值（不含 `${VAR}`），且不含 token（由 headersHelper 现取），重启后可连。
3. token 文件存在且权限 `600`（不展示 token 内容）。
4. bootstrap 退出码及摘要。
5. `/vangogh:doctor` 结果：阻塞项是否全 OK，WARN 项有哪些。
6. 当前网关返回的可用角色包列表（名称 + 版本）。
7. 免审清单：已写入（列出新增条目数）/ 用户选择跳过 / 本来就已配置齐全。
8. 如有失败项，列出下一步需要用户或维护方处理的事项。
