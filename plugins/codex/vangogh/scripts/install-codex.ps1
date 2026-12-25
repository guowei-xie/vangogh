# vangogh Codex plugin installer / updater for Windows. Usage (PowerShell):
#   powershell -ExecutionPolicy Bypass -c "irm <gateway_url>/download/codex-plugin/install-codex.ps1 | iex"
# Keep this file ASCII-only: "irm | iex" decodes it with the response charset.
# It only locates Python and downloads codex_setup.py, which does the download, check and install.
& {
    # No global "Stop": on PowerShell 5.1 a native command writing to stderr would then throw.
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $gateway = if ($env:VANGOGH_GATEWAY_URL) { $env:VANGOGH_GATEWAY_URL } else { "<gateway_url>" }
    if (-not $gateway -or $gateway -match "<.*>") {
        Write-Host "[vangogh] Gateway URL is not set. Set VANGOGH_GATEWAY_URL and retry."
        return
    }
    if (-not $env:VANGOGH_CODEX -and -not (Get-Command codex -ErrorAction SilentlyContinue)) {
        Write-Host "[vangogh] codex was not found. Install the Codex CLI and make sure it is on PATH."
        return
    }
    $vangoghHome = if ($env:VANGOGH_HOME) { $env:VANGOGH_HOME } else { Join-Path $env:USERPROFILE ".vangogh" }
    $candidates = @()
    $recorded = Join-Path $vangoghHome "codex\python"
    if (Test-Path $recorded) { $candidates += ,@((Get-Content $recorded -TotalCount 1).Trim()) }
    $candidates += ,@("py", "-3")
    $candidates += ,@("python")
    $python = $null
    foreach ($candidate in $candidates) {
        $exe = $candidate[0]
        $pre = @($candidate | Select-Object -Skip 1)
        if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
        & $exe @pre -c "import sys; raise SystemExit(sys.version_info < (3, 9))" 2>$null
        if ($LASTEXITCODE -eq 0) { $python = $candidate; break }
    }
    if (-not $python) {
        Write-Host "[vangogh] Python 3.9 or newer is required. Install it from python.org and retry."
        return
    }
    $work = Join-Path ([IO.Path]::GetTempPath()) ("vangogh-codex-" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $work | Out-Null
    try {
        $setup = Join-Path $work "codex_setup.py"
        try {
            Invoke-WebRequest -UseBasicParsing -Uri "$gateway/download/codex-plugin/codex_setup.py" -OutFile $setup -ErrorAction Stop
        } catch {
            Write-Host "[vangogh] Download failed: $($_.Exception.Message)"
            return
        }
        $exe = $python[0]
        $pre = @($python | Select-Object -Skip 1)
        & $exe @pre -I $setup --gateway $gateway
    } finally {
        Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
    }
}
