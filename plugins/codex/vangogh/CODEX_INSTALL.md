# Codex 客户端插件安装配置说明

本文档用于在用户本机安装 `vangogh` Codex 插件并完成自检。

> **操作系统提示**：以下「下载插件」「安装方式 A/B」「配置 token」「预热缓存」等章节默认是 macOS/Linux bash 写法。**Windows 用户请直接跳到文末《Windows (PowerShell) 安装路径》** —— Windows 下 `bash`、`ln -sfn`、`chmod`、`source`、`curl ... | tar` 都不可直接使用，且 PowerShell 默认写出的 UTF-8 文件会带 BOM 导致 Codex 解析 marketplace.json 失败，按 macOS 步骤照抄会卡在多处。

## Agent 执行约束

- 不要提交、上传、打印用户的 `VANGOGH_TOKEN`。
- 不要改动服务端代码或数据库配置；本任务只处理客户端插件安装。
- 需要修改用户 Codex 配置或 shell 启动文件时，先读取现有内容，再做最小增量合并，并保留备份。
- token 优先由用户手动写入本机文件，不要要求用户把 token 写进聊天记录。

## 下载插件

插件以压缩包形式发布，与 MCP 网关同源，路径固定为 `/download/codex-plugin/`。归档包内含顶层 `vangogh/` 目录：

```bash
mkdir -p ~/.vangogh/codex-plugin
curl -fsSL "<gateway_url>/download/codex-plugin/vangogh-codex-plugin-latest.tar.gz" \
  | tar -xz --strip-components=1 -C ~/.vangogh/codex-plugin
```

升级已有安装时也使用同一命令。重装前如需清理历史安装痕迹，先保留
`~/.vangogh/token`，只清理插件包、旧 symlink 和 Codex 插件缓存：

```bash
rm -rf ~/.vangogh/codex-plugin
rm -rf ~/.vangogh/plugin ~/.vangogh/plugin.bak.*
rm -rf ~/.codex/plugins/cache/local/vangogh
rm -f ~/plugins/vangogh
```

清理后重新下载插件、重新登记 marketplace，并重新执行 `codex plugin add`。
注意：`codex plugin marketplace add ...` 只登记插件来源，不会自动安装或启用插件。
如果 `codex plugin list` 里显示 `vangogh@local  not installed`，说明还需要执行
`codex plugin add vangogh@local`。

解压后做一次健全性检查：

```bash
test -f ~/.vangogh/codex-plugin/.codex-plugin/plugin.json \
  && test -f ~/.vangogh/codex-plugin/.mcp.json \
	  && test -f ~/.vangogh/codex-plugin/hooks.json \
	  && test -f ~/.vangogh/codex-plugin/commands/ask.md \
	  && test -f ~/.vangogh/codex-plugin/commands/collect.md \
	  && test -f ~/.vangogh/codex-plugin/commands/doctor.md \
	  && test -f ~/.vangogh/codex-plugin/scripts/collection_hint.py \
	  && test -f ~/.vangogh/codex-plugin/scripts/gateway_tool.py \
	  && test -f ~/.vangogh/codex-plugin/defaults/preferences.md \
  && echo OK || echo "解压失败，请检查 <gateway_url> 和归档是否正确"
```

## 安装方式 A：repo-local marketplace

适合在本仓库开发或测试。仓库已提供 `.agents/plugins/marketplace.json`，entry 指向 `./plugins/codex/vangogh`。

在本仓库根目录执行：

```bash
codex plugin marketplace add .
codex plugin add vangogh@vangogh-local
```

如果不在仓库根目录执行，把 `.` 替换为本仓库的绝对路径。

安装后确认状态：

```bash
codex plugin marketplace list
codex plugin list | sed -n '/Marketplace `vangogh-local`/,/Marketplace `/p'
```

期望看到 `vangogh@vangogh-local  installed, enabled`。如果只看到
`not installed`，补跑 `codex plugin add vangogh@vangogh-local`。

如果 Codex 已在该仓库中打开，重启 Codex 让 marketplace 和已安装插件重新加载。

## 安装方式 B：user-local marketplace

适合让插件在多个 workspace 中可用。

```bash
mkdir -p ~/plugins ~/.agents/plugins
ln -sfn ~/.vangogh/codex-plugin ~/plugins/vangogh
```

创建或合并 `~/.agents/plugins/marketplace.json`：

```json
{
  "name": "local",
  "interface": {
    "displayName": "Local Plugins"
  },
  "plugins": [
    {
      "name": "vangogh",
      "source": {
        "source": "local",
        "path": "./plugins/vangogh"
      },
      "policy": {
        "installation": "AVAILABLE",
        "authentication": "ON_INSTALL"
      },
      "category": "Productivity"
    }
  ]
}
```

如果已有 marketplace 文件，只追加 `vangogh` entry，不要替换其它插件。

登记 user-local marketplace 时，传入的路径必须是包含
`.agents/plugins/marketplace.json` 的根目录。以上示例中 marketplace 文件在
`~/.agents/plugins/marketplace.json`，因此应登记 `$HOME`，不要登记 `~/.agents`：

```bash
codex plugin marketplace add "$HOME"
codex plugin add vangogh@local
```

安装后确认状态：

```bash
codex plugin marketplace list
codex plugin list | sed -n '/Marketplace `local`/,/Marketplace `/p'
```

期望看到：

```text
vangogh@local  installed, enabled  <version>  /Users/<user>/plugins/vangogh
```

如果仍显示 `not installed`，代表 marketplace 已登记但插件尚未安装；补跑：

```bash
codex plugin add vangogh@local
```

安装成功后 Codex 会生成类似下面的缓存目录：

```text
~/.codex/plugins/cache/local/vangogh/<version>
```

## 配置运行环境

创建本地 env 文件：

```bash
mkdir -p ~/.vangogh
cat > ~/.vangogh/env <<'EOF'
export VANGOGH_GATEWAY_URL="<gateway_url>"
export VANGOGH_HOME="$HOME/.vangogh"
export VANGOGH_DATA_COLLECTOR_MODE="balanced"
export VANGOGH_TOKEN="$(cat "$HOME/.vangogh/token" 2>/dev/null || echo "")"
EOF
chmod 600 ~/.vangogh/env
```

启动 Codex 前加载该 env 文件：

```bash
source ~/.vangogh/env
codex
```

如用户希望长期生效，经用户确认后把下面这行追加到 shell 启动文件：

```bash
[ -r "$HOME/.vangogh/env" ] && source "$HOME/.vangogh/env"
```

## 配置 token

优先让用户自行写入：

```bash
mkdir -p ~/.vangogh
printf '%s' '<token>' > ~/.vangogh/token
chmod 600 ~/.vangogh/token
```

写入或更新 token 后，必须重新 `source ~/.vangogh/env` 并重启 Codex，让 MCP server 进程拿到新的 `VANGOGH_TOKEN`。

## 预热缓存

token 配置后执行：

```bash
bash ~/.vangogh/codex-plugin/scripts/bootstrap.sh
```

退出码语义：

- `0`：全部成功
- `1`：token 或 gateway 配置缺失
- `2`：部分角色拉取失败，可继续重启 Codex，SessionStart hook 会自动重试

## 使用与自检

Codex 重启并启用插件后，在 composer 输入 `/vangogh`、`/数据分析团队`、`+vangogh` 或 `/vangogh`，常用入口是 `ask` / `collect` / `doctor`。业务提问优先选择 `调用 ask` / `/vangogh ask`。

本轮成功取数后如需显式整理反馈，选择 `/vangogh collect`。安装、token、gateway、MCP 或缓存问题再选择 `/vangogh doctor` 执行完整自检。

如果 Codex 本会话没有暴露 vangogh MCP namespace，但 `VANGOGH_GATEWAY_URL` 可达，按 `/vangogh ask` 输出的提示使用受控 fallback helper，不要手写 curl/python 直连网关：

```bash
python3 ~/.vangogh/codex-plugin/scripts/gateway_tool.py run_query --role-code <role> --payload-json '<json>'
python3 ~/.vangogh/codex-plugin/scripts/gateway_tool.py run_template_sql --role-code <role> --payload-json '<json>'
python3 ~/.vangogh/codex-plugin/scripts/gateway_tool.py describe_table --role-code <role> --payload-json '<json>'
python3 ~/.vangogh/codex-plugin/scripts/gateway_tool.py list_tables --role-code <role> --payload-json '{}'
```

业务问答结束前，`/vangogh ask` 会用 `collection_hint.py` 做一次轻量兜底判断；如果本轮存在多次失败、口径修正、表/字段元数据不一致等可沉淀信号，只提示是否整理候选，不会自动上报。

`/vangogh collect` 的反馈提交同样走受控 helper。它会从 staging 文件中筛选
用户确认的候选、调用 `submit_feedback`、成功后删除 staging；失败时保留
staging 便于重试：

```bash
python3 ~/.vangogh/codex-plugin/scripts/gateway_tool.py submit_feedback --role-code <role> --staging-path <staging_json> --confirm-ids C1,C2 --payload-json '{}'
```

如需在 shell 中快速检查基础环境，也可以执行：

```bash
test -n "$VANGOGH_GATEWAY_URL" && echo "[OK] gateway=$VANGOGH_GATEWAY_URL" || echo "[FAIL] VANGOGH_GATEWAY_URL 未设置"
test -s ~/.vangogh/token && test "$(stat -f '%Lp' ~/.vangogh/token 2>/dev/null || stat -c '%a' ~/.vangogh/token 2>/dev/null)" = "600" \
  && echo "[OK] token 已配置且权限为 600" || echo "[FAIL] token 未配置或权限不是 600"
python3 ~/.vangogh/codex-plugin/scripts/list_cached_roles.py ~/.vangogh/cache
```

验收标准：

- `VANGOGH_GATEWAY_URL` 已设置且 `/healthz` 可达。
- token 文件存在且权限为 `600`。
- `bash ~/.vangogh/codex-plugin/scripts/bootstrap.sh` 可拉取至少一个角色包。
- Codex 重启后，插件能在 marketplace 中安装并启用。
- Codex composer 输入 `/vangogh`、`/数据分析团队`、`+vangogh` 或 `/vangogh` 后可看到 `ask` / `collect` / `doctor`。
- 会话启动时，Codex 能收到 vangogh 角色 additional context。

---

## Windows (PowerShell) 安装路径

> 面向 Windows 用户。**前面所有 bash 命令都不要直接照搬**，本节给出 PowerShell 等价步骤，并把已知踩坑写在每一步注意事项中。

### 已知坑（先看一遍再动手）

1. **不要直接运行 `codex`**：PowerShell 会优先命中 `%APPDATA%\npm\codex.ps1`，被默认执行策略拦截；同时 `WindowsApps\codex.exe` 从当前上下文直接调用会报 `Access is denied`。统一改用 npm 生成的 `.cmd` shim：`%APPDATA%\npm\codex.cmd`。
2. **PowerShell 写 marketplace.json 必须无 BOM**：`Set-Content -Encoding UTF8` 在旧版本会写入 UTF-8 BOM，Codex 解析器会判 `invalid JSON`。必须用 `.NET UTF8Encoding($false)` 写。
3. **bootstrap 与 hooks 依赖 bash**：插件里的 `bootstrap.sh` 和 hooks 都是 `.sh`，Windows PATH 默认没 bash。先装 Git for Windows，把 `C:\Program Files\Git\bin` 加进用户 PATH，并使用 `bash.exe` 完整路径调用。
4. **内网网关可能要提权网络**：默认沙箱网络受限时，`Invoke-WebRequest <gateway_url>` 和 `/healthz` 检查需要在提权（管理员）PowerShell 中执行。
5. **Codex CLI 版本可能没有 `plugin add`**：部分 `codex-cli`（如 0.128.0）只支持 `plugin marketplace add/upgrade/remove`，没有 `plugin add` / `plugin list` 子命令。此时改为手动编辑 `~/.codex/config.toml`（见下文）。
6. **本地 marketplace 不支持 `marketplace upgrade`**：`codex plugin marketplace upgrade local` 只对 Git marketplace 生效，本地 marketplace 跑会报错，忽略即可，重新执行 `marketplace add` 或重启 Codex 即可刷新。
7. **`setx` 写的是后续进程可见的用户级变量**：当前 PowerShell / Codex Desktop 进程不会立刻刷新，**必须重启 Codex Desktop** 才能生效。
8. **不要用 `Copy-Item -LiteralPath ... '*'` 复制插件目录**：`-LiteralPath` 不展开通配符，会漏文件；改用 `robocopy <src> <dst> /MIR`。
9. **读取插件 JSON 必须显式指定 `-Encoding UTF8`**：PowerShell 默认编码会把中文 JSON 读坏，导致 `ConvertFrom-Json` 失败。

下文中统一用变量 `$codex` 指向 cmd shim：

```powershell
$codex = "$env:APPDATA\npm\codex.cmd"   # 不要写成 codex / codex.ps1 / WindowsApps\codex.exe
```

### 0. 准备 bash

```powershell
# 检查 bash 是否在 PATH
where.exe bash 2>$null

# 没有则把 Git Bash 加入用户 PATH（一次性追加，不覆盖既有 PATH）
$git = "C:\Program Files\Git\bin"
if ((Test-Path "$git\bash.exe") -and -not (($env:Path -split ';') -contains $git)) {
  $userPath = [Environment]::GetEnvironmentVariable('Path','User')
  setx PATH "$userPath;$git"
}
```

`setx PATH` 只对后续 shell 可见，本次 PowerShell 内的 `bootstrap.sh` 调用务必用 `bash.exe` 完整路径。

### 1. 下载并解压插件

```powershell
$plugRoot = "$env:USERPROFILE\.vangogh\codex-plugin"
New-Item -ItemType Directory -Force -Path $plugRoot | Out-Null

$tar = "$env:USERPROFILE\.vangogh\vangogh-codex-plugin-latest.tar.gz"
Invoke-WebRequest -UseBasicParsing `
  -Uri "<gateway_url>/download/codex-plugin/vangogh-codex-plugin-latest.tar.gz" `
  -OutFile $tar
# Windows 10/11 内置 tar，可直接使用
tar -xzf $tar --strip-components=1 -C $plugRoot
```

健全性检查：

```powershell
@(
  ".codex-plugin\plugin.json",
  ".mcp.json",
  "hooks.json",
  "commands\ask.md",
  "commands\collect.md",
  "commands\doctor.md",
  "scripts\collection_hint.py",
  "scripts\gateway_tool.py",
  "defaults\preferences.md"
) | ForEach-Object {
  if (-not (Test-Path "$plugRoot\$_")) { Write-Error "missing: $_" }
}
```

### 2. 创建本地插件入口（junction，不要用 symlink）

```powershell
New-Item -ItemType Directory -Force -Path "$env:USERPROFILE\plugins" | Out-Null
$link = "$env:USERPROFILE\plugins\vangogh"
if (Test-Path $link) { Remove-Item -Force $link }
cmd /c mklink /J "$link" "$plugRoot"
```

Windows 上 junction（`/J`）比 symlink 兼容性好，且不需要管理员权限。

### 3. 写入 marketplace.json（必须 UTF-8 无 BOM）

```powershell
$mpDir  = "$env:USERPROFILE\.agents\plugins"
New-Item -ItemType Directory -Force -Path $mpDir | Out-Null
$mpPath = "$mpDir\marketplace.json"

# 已有 marketplace 时，请手动合并 vangogh entry，不要直接覆盖其它插件
$json = @'
{
  "name": "local",
  "interface": { "displayName": "Local Plugins" },
  "plugins": [
    {
      "name": "vangogh",
      "source": { "source": "local", "path": "./plugins/vangogh" },
      "policy": { "installation": "AVAILABLE", "authentication": "ON_INSTALL" },
      "category": "Productivity"
    }
  ]
}
'@
[System.IO.File]::WriteAllText($mpPath, $json, (New-Object System.Text.UTF8Encoding($false)))
```

### 4. 登记 marketplace 并安装

`codex plugin marketplace add` 传入的路径必须是包含 `.agents/plugins/marketplace.json` 的根目录，因此登记 `$env:USERPROFILE` 而非 `~/.agents`。

```powershell
& $codex plugin marketplace add "$env:USERPROFILE"

# 若当前 CLI 支持 plugin add：
& $codex plugin add vangogh@local
& $codex plugin marketplace list
& $codex plugin list
```

如果你的 `codex` 是较老版本（如 0.128.0），`plugin add` / `plugin list` 不存在，需要手动编辑 `%USERPROFILE%\.codex\config.toml`，**追加**以下两段（保留既有内容）：

```toml
[marketplaces.local]
path = "C:\\Users\\<user>"

[plugins."vangogh@local"]
enabled = true
```

然后重启 Codex Desktop，Codex 会自行生成插件缓存目录：

```text
%USERPROFILE%\.codex\plugins\cache\local\vangogh\<version>
```

本地 marketplace 不支持 `codex plugin marketplace upgrade local`，需要更新时重新跑 `marketplace add` 或重启 Codex 即可。

### 5. 配置环境变量（setx，必须重启 Codex Desktop）

Windows 下没有 `~/.vangogh/env` source 模式，改用用户级环境变量：

```powershell
setx VANGOGH_GATEWAY_URL "<gateway_url>"
setx VANGOGH_HOME        "$env:USERPROFILE\.vangogh"
setx VANGOGH_DATA_COLLECTOR_MODE             "balanced"
# VANGOGH_TOKEN：仅当 .mcp.json 通过环境变量替换才能拉起 MCP 时才设置；
# 默认推荐继续走 token 文件（见下一步），避免 token 出现在 setx 历史里。
```

`setx` 写入后**当前进程读不到**新值，必须重启 Codex Desktop。**禁止把 token 打印到日志或粘贴到聊天**。

### 6. 配置 token 文件并收回权限

```powershell
$tokenDir  = "$env:USERPROFILE\.vangogh"
$tokenPath = "$tokenDir\token"
New-Item -ItemType Directory -Force -Path $tokenDir | Out-Null

# 推荐直接用记事本/编辑器粘贴 token；或：
'<token>' | Out-File -NoNewline -Encoding ascii $tokenPath

icacls $tokenPath /inheritance:r | Out-Null
icacls $tokenPath /grant:r "${env:USERNAME}:(R,W)" | Out-Null
```

> 注意：`"${env:USERNAME}:(R,W)"` 中 `${env:USERNAME}` 必须用 `${...}` 整体包起来，否则 PowerShell 会把后面的 `:` 误判为变量类型分隔符，icacls 会报参数错误。

### 7. 预热缓存（用 Git Bash 完整路径调用）

```powershell
& "C:\Program Files\Git\bin\bash.exe" "$env:USERPROFILE\.vangogh\codex-plugin\scripts\bootstrap.sh"
```

退出码语义同 macOS 章节：`0` 全部成功，`1` token/gateway 缺失，`2` 部分角色拉取失败。

### 8. 验收

```powershell
# 网关健康检查（必要时切到提权 PowerShell）
(Invoke-WebRequest -UseBasicParsing -Uri "<gateway_url>/healthz").Content
# 期望：{"status":"ok"}

Test-Path "$env:USERPROFILE\.vangogh\token"
Test-Path "$env:USERPROFILE\.codex\plugins\cache\local\vangogh"

# 读取 plugin manifest 时必须显式 UTF-8
Get-Content "$plugRoot\.codex-plugin\plugin.json" -Encoding UTF8 | ConvertFrom-Json | Select-Object name, version
```

重启 Codex Desktop 后，composer 输入 `/vangogh`、`+vangogh` 应能看到子命令 `ask` / `collect` / `doctor`。

### 9. 重装 / 升级

升级（覆盖式重新下载解压）：重复第 1 步即可，`tar --strip-components=1` 会覆盖旧文件；之后重启 Codex Desktop。如果需要完全重装，按这个顺序清理（保留 `~/.vangogh/token`）：

```powershell
Remove-Item -Recurse -Force "$env:USERPROFILE\.vangogh\codex-plugin" -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force "$env:USERPROFILE\.codex\plugins\cache\local\vangogh" -ErrorAction SilentlyContinue
Remove-Item -Force         "$env:USERPROFILE\plugins\vangogh" -ErrorAction SilentlyContinue
```

如确需在 Windows 上做镜像复制（例如把插件目录复制到另一位置），用 `robocopy <src> <dst> /MIR`，**不要**用 `Copy-Item -LiteralPath ... '*'`（`-LiteralPath` 不展开通配符）。

> **后续优化方向**：理想方案是单独提供一个 Windows PowerShell 一键安装脚本（`install.ps1`），把上述步骤、BOM、icacls、bash.exe 路径、CLI 版本差异都封装掉，避免每位 Windows 用户都踩一遍同样的坑。
