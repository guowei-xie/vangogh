<#
vangogh —— Claude Code 桌面 App 一键安装器（Windows / PowerShell）。

为什么单独有桌面安装器：桌面 App 启动时不继承交互 shell 环境，插件 .mcp.json 里的
${VANGOGH_GATEWAY_URL} / ${VANGOGH_TOKEN} 取不到值、MCP 注册失败。本脚本安装时把真实 URL + token
烘焙进已安装插件的 .mcp.json（具体值，不依赖环境变量），所以**不需要 setx VANGOGH_***
（规避「setx 不刷新当前进程、必须重启」的坑）。

用法（建议在普通 PowerShell 执行；内网网关受限时用提权 PowerShell）：
  powershell -ExecutionPolicy Bypass -File install-desktop.ps1 -Token <token>
  powershell -ExecutionPolicy Bypass -File install-desktop.ps1 -Token <token> -GatewayUrl http://10.0.0.1:8089
  powershell -ExecutionPolicy Bypass -File install-desktop.ps1 -Fresh -Token <token>

已知坑（沿用 Codex Windows 安装经验）：
  1. settings.json / env / .mcp.json 必须 UTF-8 无 BOM，否则 Claude Code 解析失败。
  2. hooks 是 .sh：Windows 下桌面 App 以 bash 运行 hook，必须装 Git for Windows 并把
     C:\Program Files\Git\bin 加进 PATH，否则 SessionStart/PreToolUse 静默失效。
  3. token 不要打印到日志或粘贴到聊天。
#>
[CmdletBinding()]
param(
  [string]$Token = "",
  [string]$GatewayUrl = "",
  [switch]$Fresh
)

$ErrorActionPreference = "Stop"

# 构建时由 build_plugin_release.sh 把 <gateway_url> 替换成真实地址；源码树保持占位符。
$GatewayUrlDefault = "<gateway_url>"

function Info($msg) { Write-Host "[install-desktop] $msg" }
function Die($msg)  { Write-Host "[install-desktop] [FAIL] $msg" -ForegroundColor Red; exit 1 }

function Write-Utf8NoBom($path, $content) {
  $enc = New-Object System.Text.UTF8Encoding($false)
  # 统一 LF：env 文件会被 Git Bash source，CRLF 会带进 $'\r' 污染变量值。
  $content = $content -replace "`r`n", "`n"
  [System.IO.File]::WriteAllText($path, $content, $enc)
}

$VangoghHome  = Join-Path $env:USERPROFILE ".vangogh"
$PluginDir = Join-Path $VangoghHome "plugin"
$TokenPath = Join-Path $VangoghHome "token"
$EnvPath   = Join-Path $VangoghHome "env"
$Settings  = Join-Path $env:USERPROFILE ".claude\settings.json"

# --- 解析网关地址 ---
if (-not $GatewayUrl) {
  if ($env:VANGOGH_GATEWAY_URL) { $GatewayUrl = $env:VANGOGH_GATEWAY_URL } else { $GatewayUrl = $GatewayUrlDefault }
}
# 守卫不能写死 <gateway_url> 字面量：build 的 subst_placeholders 会把它一并替换成真实地址，
# 守卫就会对真实网关误报。改为匹配任意残留的 <...> 占位符（真实 URL 不含尖括号）。
if (-not $GatewayUrl -or $GatewayUrl -like "*<*>*") {
  Die "网关地址未确定。请用 -GatewayUrl <url> 或设置 `$env:VANGOGH_GATEWAY_URL（dev 源码树未替换占位符时必需）。"
}
$GatewayUrl = $GatewayUrl.TrimEnd("/")
if ($GatewayUrl -notmatch "://") { $GatewayUrl = "http://$GatewayUrl" }

# --- 定位 Python ---
$PyCmd = $null
$PyBase = @()
foreach ($cand in @("py", "python", "python3")) {
  $cmd = Get-Command $cand -ErrorAction SilentlyContinue
  if ($cmd) {
    if ($cand -eq "py") { $PyCmd = "py"; $PyBase = @("-3") } else { $PyCmd = $cmd.Source; $PyBase = @() }
    break
  }
}
if (-not $PyCmd) { Die "未找到 Python（合并 settings.json / 烘焙 MCP 配置都依赖它）。" }
function Invoke-Py { param([string[]]$PyArgs, [string]$StdIn)
  if ($StdIn) { $StdIn | & $PyCmd @PyBase @PyArgs }
  else        { & $PyCmd @PyBase @PyArgs }
}

# --- 定位 Git Bash（hooks 依赖） ---
$BashExe = $null
$gitBin = "C:\Program Files\Git\bin\bash.exe"
if (Test-Path $gitBin) { $BashExe = $gitBin }
else {
  $w = Get-Command bash -ErrorAction SilentlyContinue
  if ($w) { $BashExe = $w.Source }
}

# --- 1. 网关可达性 ---
Info "检查网关可达性：$GatewayUrl/healthz"
try { Invoke-WebRequest -UseBasicParsing -Uri "$GatewayUrl/healthz" -TimeoutSec 5 | Out-Null }
catch { Die "网关不可达：$GatewayUrl/healthz —— 请确认网络/VPN、地址或服务端（内网网关可能需提权 PowerShell）。" }
Info "[OK] 网关可达"

# --- 2. token ---
if ($Fresh -and (Test-Path $VangoghHome)) {
  Info "-Fresh：清除历史残留 $VangoghHome（含 token / 缓存）"
  Remove-Item -Recurse -Force $VangoghHome -ErrorAction SilentlyContinue
}
New-Item -ItemType Directory -Force -Path $VangoghHome | Out-Null
if (-not $Token) { if ($env:VANGOGH_TOKEN) { $Token = $env:VANGOGH_TOKEN } }
if (-not $Token -and (Test-Path $TokenPath)) {
  $Token = (Get-Content -Raw -Encoding UTF8 $TokenPath).Trim()
  Info "复用既有 token（.vangogh\token）"
}
if (-not $Token) { Die "缺少 token。请用 -Token <token> 或设置 `$env:VANGOGH_TOKEN（向管理员申请）。" }
Write-Utf8NoBom $TokenPath ($Token.Trim())
# 收紧权限（去继承，只留当前用户读写）
icacls $TokenPath /inheritance:r | Out-Null
icacls $TokenPath /grant:r "${env:USERNAME}:(R,W)" | Out-Null
Info "[OK] token 已写入 .vangogh\token（已 icacls 收权限，不回显内容）"

# --- 3. 下载并解压插件 ---
Info "下载并解压插件 → $PluginDir"
New-Item -ItemType Directory -Force -Path $PluginDir | Out-Null
$tar = Join-Path $VangoghHome "vangogh-plugin-latest.tar.gz"
try {
  Invoke-WebRequest -UseBasicParsing -Uri "$GatewayUrl/download/claude-plugin/vangogh-plugin-latest.tar.gz" -OutFile $tar
} catch { Die "插件下载失败：$GatewayUrl/download/claude-plugin/vangogh-plugin-latest.tar.gz" }
# Windows 10/11 内置 bsdtar
tar -xzf $tar --strip-components=1 -C $PluginDir
if ($LASTEXITCODE -ne 0) { Die "tar 解压失败（exit $LASTEXITCODE）" }
foreach ($f in @("plugin.json", ".claude-plugin\marketplace.json", ".mcp.json",
                 "defaults\preferences.md", "scripts\render_mcp_config.py", "scripts\bootstrap.sh")) {
  if (-not (Test-Path (Join-Path $PluginDir $f))) { Die "解压不完整，缺 $f —— 请检查归档与网关。" }
}
Info "[OK] 插件已解压且文件齐全"

# --- 4. 写运行环境（供 Git Bash hooks / bootstrap 自取；桌面 MCP 不靠它） ---
$envContent = @"
export VANGOGH_GATEWAY_URL="$GatewayUrl"
export VANGOGH_HOME="`$HOME/.vangogh"
export VANGOGH_TOKEN="`$(cat "`$HOME/.vangogh/token" 2>/dev/null || echo "")"
"@
Write-Utf8NoBom $EnvPath $envContent
Info "[OK] 已写 .vangogh\env（UTF-8 无 BOM / LF）"

# --- 5. 合并 settings.json（启用插件 + 登记本地目录 marketplace，UTF-8 无 BOM） ---
New-Item -ItemType Directory -Force -Path (Split-Path $Settings) | Out-Null
if (Test-Path $Settings) { Copy-Item $Settings "$Settings.bak.$(Get-Date -Format yyyyMMddHHmmss)" -ErrorAction SilentlyContinue }
# 登记动作（启用键 + 本地 marketplace 形态）由 render_mcp_config.py 统一持有，两端安装器共用。
# render 用 Python utf-8 写出（无 BOM），与本脚本其它写文件保持一致。
Invoke-Py -PyArgs @((Join-Path $PluginDir "scripts\render_mcp_config.py"),
  "--target", "enable-plugin", "--settings-path", $Settings, "--plugin-dir", $PluginDir)
if ($LASTEXITCODE -ne 0) { Die "登记插件到 settings.json 失败" }
Info "[OK] settings.json 已启用插件并登记本地 marketplace（vangogh-internal）"

# --- 6. 烘焙具体 MCP 配置（桌面端关键步骤） ---
Info "把真实 URL + token 烘焙进 $PluginDir\.mcp.json"
$env:VANGOGH_HOME = $VangoghHome
Invoke-Py -PyArgs @((Join-Path $PluginDir "scripts\render_mcp_config.py"),
  "--target", "plugin", "--gateway-url", $GatewayUrl,
  "--token-file", $TokenPath, "--plugin-dir", $PluginDir)
if ($LASTEXITCODE -ne 0) { Die "烘焙 MCP 配置失败" }
# .mcp.json 含 token，icacls 收权限
$mcpPath = Join-Path $PluginDir ".mcp.json"
icacls $mcpPath /inheritance:r | Out-Null
icacls $mcpPath /grant:r "${env:USERNAME}:(R,W)" | Out-Null

# --- 7. 预热缓存（需 Git Bash） ---
if ($BashExe) {
  Info "预热角色包缓存（bootstrap，经 Git Bash）"
  & $BashExe (Join-Path $PluginDir "scripts\bootstrap.sh")
  $bootRc = $LASTEXITCODE
  switch ($bootRc) {
    0 { Info "[OK] bootstrap 成功" }
    2 { Info "[WARN] bootstrap 部分角色拉取失败，重启后 SessionStart 会自动重试" }
    default { Info "[WARN] bootstrap 退出码 $bootRc（token/gateway 配置问题，可重跑）" }
  }
} else {
  Info "[WARN] 未检测到 Git Bash —— 跳过 bootstrap，且 hooks 在桌面端无法运行！"
  Info "       请安装 Git for Windows，把 C:\Program Files\Git\bin 加进 PATH 后重跑本脚本。"
}

# --- 收尾指引 ---
@"

============================================================
[install-desktop] 安装步骤已完成。请按下面收尾：

1) 完整重启 Claude Code（按你的客户端方式，hooks / MCP / commands 都只在重启后加载）：
   - 桌面 App（从图标/开始菜单启动）：完全退出 Claude Code Desktop（整体退出，不是关窗口），再重新打开。
   - 终端 CLI（终端里运行 claude）：完整退出后在任意终端重新运行 claude 即可（.mcp.json 已烘焙，无需 source env）。

2) 重启后执行：
     /vangogh doctor
     /vangogh role status

3) 验收要点：
   - /mcp 里 vangogh 的 URL 应为真实 $GatewayUrl/mcp/v1（不是 `${...} 字面量），Auth √。
   - claude plugin details vangogh 应显示 Hooks 2（SessionStart / PreToolUse）。
   - hooks 依赖 Git Bash：确认 C:\Program Files\Git\bin 在 PATH。

如换过 token：重跑 /vangogh token-set <new>（会自动重烘焙 MCP 配置），再重启桌面 App。
============================================================
"@ | Write-Host
Info "done"
