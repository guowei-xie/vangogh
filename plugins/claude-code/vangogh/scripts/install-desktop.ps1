<#
vangogh —— Claude Code 桌面 App 一键安装器（Windows / PowerShell）。

MCP 连接配置只含网关地址（发布包已写好；-GatewayUrl 换地址时这里改写）；token 存在
.vangogh\token，由 headersHelper（经 Git Bash 运行 scripts/mcp_headers.sh）每次连接时现取，
不写进任何配置文件，所以**不需要 setx VANGOGH_***。

用法（建议在普通 PowerShell 执行；内网网关受限时用提权 PowerShell）：
  powershell -ExecutionPolicy Bypass -File install-desktop.ps1 -Token <token>
  powershell -ExecutionPolicy Bypass -File install-desktop.ps1 -Token <token> -GatewayUrl http://10.0.0.1:8089
  powershell -ExecutionPolicy Bypass -File install-desktop.ps1 -Fresh -Token <token>
    （-Fresh 只清 Claude Code 版的插件与缓存；token、个人偏好、Codex 版都保留）

已知坑（沿用 Codex Windows 安装经验）：
  1. settings.json / env / .mcp.json 必须 UTF-8 无 BOM，否则 Claude Code 解析失败。
  2. hooks 是 .sh：Windows 下桌面 App 以 bash 运行 hook，必须装 Git for Windows 并把
     C:\Program Files\Git\bin 加进 PATH，否则 SessionStart 静默失效。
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
if ($GatewayUrl -notmatch '^(https://|http://localhost|http://127\.0\.0\.1)') {
  Info "[WARN] 网关地址不是 https（$GatewayUrl）：插件能装，但自动更新只走 https，不会生效。"
}

# Claude Code 版本：连接时现取 token 依赖 headersHelper，需要 1.0.119 以上。检测不到不拦。
$claudeCmd = Get-Command claude -ErrorAction SilentlyContinue
if ($claudeCmd) {
  $verText = (& claude --version 2>$null | Out-String)
  if ($verText -match '(\d+\.\d+\.\d+)') {
    if ([version]$Matches[1] -lt [version]"1.0.119") {
      Info "[WARN] Claude Code 版本 $($Matches[1]) 低于 1.0.119，vangogh 连不上：请先升级 Claude Code。"
    }
  }
}

# --- 定位 Python ---
$PyCmd = $null
$PyBase = @()
# Windows 自带的 python / python3 可能是应用商店占位程序（路径在 WindowsApps 下，运行没有输出、
# 退出码非 0）。只看命令存不存在会选中它，所以要真跑一次 --version 确认。
function Test-PyCandidate { param([string]$Exe, [string[]]$Base)
  if ($Exe -like "*\WindowsApps\*") { return $false }
  try { $ver = (& $Exe @Base --version 2>&1 | Out-String) } catch { return $false }
  return ($ver -match '^\s*Python \d')
}
foreach ($cand in @("py", "python", "python3")) {
  $cmd = Get-Command $cand -ErrorAction SilentlyContinue
  if (-not $cmd) { continue }
  if ($cand -eq "py") { $exe = "py"; $base = @("-3") } else { $exe = $cmd.Source; $base = @() }
  if (Test-PyCandidate $exe $base) { $PyCmd = $exe; $PyBase = $base; break }
}
if (-not $PyCmd) { Die "未找到可用的 Python（合并 settings.json / 写 MCP 配置都依赖它）。请从 python.org 安装 Python 3；应用商店的 python 占位程序不算。" }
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

# --- 2. token（先确定拿得到，再动任何东西）---
if (-not $Token) { if ($env:VANGOGH_TOKEN) { $Token = $env:VANGOGH_TOKEN } }
if (-not $Token -and (Test-Path $TokenPath)) {
  $Token = (Get-Content -Raw -Encoding UTF8 $TokenPath).Trim()
  Info "复用既有 token（.vangogh\token）"
}
if (-not $Token) { Die "缺少 token。请用 -Token <token> 或设置 `$env:VANGOGH_TOKEN（向管理员申请）。" }
New-Item -ItemType Directory -Force -Path $VangoghHome | Out-Null
if ($Fresh) {
  # 只删 Claude Code 版自己的东西；token、个人偏好、Codex 版（codex\、cache\codex\）都保留
  Info "-Fresh：清除 Claude Code 版的插件、缓存与待更新包（保留 token / 个人偏好 / Codex 版）"
  foreach ($p in @($PluginDir, "$PluginDir.prev", (Join-Path $VangoghHome ".staging"), $EnvPath)) {
    if (Test-Path $p) { Remove-Item -Recurse -Force $p -ErrorAction SilentlyContinue }
  }
  $cacheDir = Join-Path $VangoghHome "cache"
  if (Test-Path $cacheDir) {
    Get-ChildItem -Force $cacheDir | Where-Object { $_.Name -ne "codex" } |
      Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
  }
}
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
  Invoke-WebRequest -UseBasicParsing -TimeoutSec 300 -Uri "$GatewayUrl/download/claude-plugin/vangogh-plugin-latest.tar.gz" -OutFile $tar
} catch { Die "插件下载失败：$GatewayUrl/download/claude-plugin/vangogh-plugin-latest.tar.gz" }
# 校验 sha256：拿不到服务端校验值或对不上就停，防止安装包被篡改
try {
  $meta = Invoke-RestMethod -UseBasicParsing -TimeoutSec 10 -Uri "$GatewayUrl/download/claude-plugin/plugin-version.json"
} catch { $meta = $null }
if (-not $meta -or -not $meta.sha256) { Remove-Item -Force $tar; Die "拿不到服务端的 sha256（plugin-version.json），停止安装。" }
$actual = (Get-FileHash -Algorithm SHA256 $tar).Hash.ToLower()
if ($actual -ne $meta.sha256.ToLower()) { Remove-Item -Force $tar; Die "安装包校验失败（sha256 不符），停止安装。" }
Info "[OK] 安装包校验通过"
# Windows 10/11 内置 bsdtar
tar -xzf $tar --strip-components=1 -C $PluginDir
if ($LASTEXITCODE -ne 0) { Die "tar 解压失败（exit $LASTEXITCODE）" }
Remove-Item -Force $tar -ErrorAction SilentlyContinue
foreach ($f in @(".claude-plugin\plugin.json", ".claude-plugin\marketplace.json", ".mcp.json",
                 "defaults\preferences.md", "scripts\render_mcp_config.py", "scripts\mcp_headers.sh",
                 "scripts\bootstrap.sh")) {
  if (-not (Test-Path (Join-Path $PluginDir $f))) { Die "解压不完整，缺 $f —— 请检查归档与网关。" }
}
Info "[OK] 插件已解压且文件齐全"

# --- 4. 写运行环境（供 Git Bash hooks / bootstrap 自取网关地址；token 不进这里） ---
$envContent = @"
export VANGOGH_GATEWAY_URL="$GatewayUrl"
export VANGOGH_HOME="`$HOME/.vangogh"
"@
Write-Utf8NoBom $EnvPath $envContent
Info "[OK] 已写 .vangogh\env（UTF-8 无 BOM / LF）"

# --- 5. 合并 settings.json（启用插件 + 登记本地目录 marketplace，UTF-8 无 BOM） ---
New-Item -ItemType Directory -Force -Path (Split-Path $Settings) | Out-Null
# 旧版走降级位时把明文 token 写进过 settings.json：先清掉（旧备份里的抹成 ***），下面的备份就不带 token
Invoke-Py -PyArgs @((Join-Path $PluginDir "scripts\render_mcp_config.py"),
  "--target", "cleanup-legacy-token", "--settings-path", $Settings)
Write-Utf8NoBom (Join-Path $VangoghHome ".done-token-cleanup-v1") ""
if (Test-Path $Settings) { Copy-Item $Settings "$Settings.bak.$(Get-Date -Format yyyyMMddHHmmss)" -ErrorAction SilentlyContinue }
# 登记动作（启用键 + 本地 marketplace 形态）由 render_mcp_config.py 统一持有，两端安装器共用。
# render 用 Python utf-8 写出（无 BOM），与本脚本其它写文件保持一致。
Invoke-Py -PyArgs @((Join-Path $PluginDir "scripts\render_mcp_config.py"),
  "--target", "enable-plugin", "--settings-path", $Settings, "--plugin-dir", $PluginDir)
if ($LASTEXITCODE -ne 0) { Die "登记插件到 settings.json 失败" }
Info "[OK] settings.json 已启用插件并登记本地 marketplace（vangogh-internal）"

# --- 6. 写 MCP 连接地址（token 不写，连接时由 headersHelper 现取） ---
Info "把网关地址写进 $PluginDir\.mcp.json"
$env:VANGOGH_HOME = $VangoghHome
Invoke-Py -PyArgs @((Join-Path $PluginDir "scripts\render_mcp_config.py"),
  "--target", "plugin", "--gateway-url", $GatewayUrl, "--plugin-dir", $PluginDir)
if ($LASTEXITCODE -ne 0) { Die "写 MCP 连接配置失败" }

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
   - 终端 CLI（终端里运行 claude）：完整退出后在任意终端重新运行 claude 即可（无需 source env）。

2) 重启后执行：
     /vangogh:doctor
     /vangogh:role-status

3) 验收要点：
   - /mcp 里 vangogh 的 URL 应为真实 $GatewayUrl/mcp/v1（不是 `${...} 字面量），Auth √。
   - claude plugin details vangogh 应显示 Hooks 1（SessionStart）。
   - hooks 依赖 Git Bash：确认 C:\Program Files\Git\bin 在 PATH。

如换过 token：运行 /vangogh:token-set <new> 即可，下一次连接自动换用，不用重启。
============================================================
"@ | Write-Host
Info "done"
