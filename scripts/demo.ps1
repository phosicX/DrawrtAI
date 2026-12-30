#requires -Version 5.1
<#
.SYNOPSIS
    DrawrtAI demo preparation: start service -> warm up -> smoke test (#10).

.DESCRIPTION
    Runs the three steps in order and stops at the first failure:
      1. start the backend (uvicorn) and wait for GET /api/health
      2. warm up the model checkpoint (scripts/warmup.py)
      3. smoke-test the two real ComfyUI workflows (pytest -m gpu)

    On success the server keeps running for the demo. Use -NoWait to stop it and
    exit instead (useful for CI / quick checks). Every failure prints the reason
    and the tail of the server log, then stops the server it started itself.

.EXAMPLE
    .\scripts\demo.ps1
    .\scripts\demo.ps1 -Port 8000 -NoWait
    .\scripts\demo.ps1 -SkipSmoke
#>
[CmdletBinding()]
param(
    [int]$Port = 8000,
    [string]$BindHost = '0.0.0.0',
    [string]$Python,
    [string]$LogDir,
    [int]$HealthTimeoutSec = 40,
    [switch]$SkipWarmup,
    [switch]$SkipSmoke,
    [switch]$NoWait
)

$ErrorActionPreference = 'Stop'

# Native tools (python) emit UTF-8; keep the console decoder in sync so Chinese reasons stay readable.
$env:PYTHONIOENCODING = 'utf-8'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

$root = Split-Path -Parent $PSScriptRoot
# When uvicorn listens on 0.0.0.0, probe loopback; otherwise probe the bound address.
$localHost = if ($BindHost -eq '0.0.0.0' -or $BindHost -eq '::') { '127.0.0.1' } else { $BindHost }
$script:server = $null
$logDirectory = if ($LogDir) { $LogDir } else { Join-Path $root 'var' }
$script:logOut = Join-Path $logDirectory 'demo-server.out.log'
$script:logErr = Join-Path $logDirectory 'demo-server.err.log'

function Resolve-Python {
    if ($Python) {
        if (-not (Test-Path -LiteralPath $Python)) {
            throw "python not found: $Python"
        }
        return $Python
    }
    $venvPython = Join-Path $root '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $venvPython) { return $venvPython }
    return 'python'
}

function Show-LogTail {
    foreach ($path in @($script:logOut, $script:logErr)) {
        if (Test-Path -LiteralPath $path) {
            Write-Host "--- $path (tail) ---"
            Get-Content -LiteralPath $path -Tail 20 -ErrorAction SilentlyContinue
        }
    }
}

function Stop-DemoServer {
    if ($script:server -and -not $script:server.HasExited) {
        Stop-Process -Id $script:server.Id -Force -ErrorAction SilentlyContinue
        Start-Sleep -Milliseconds 300
    }
    $script:server = $null
}

function Fail([string]$Reason) {
    Write-Host ''
    Write-Host "DEMO FAIL: $Reason" -ForegroundColor Red
    Show-LogTail
    Stop-DemoServer
    exit 1
}

function Wait-Health {
    $deadline = (Get-Date).AddSeconds($HealthTimeoutSec)
    $url = "http://${localHost}:$Port/api/health"
    while ((Get-Date) -lt $deadline) {
        if ($script:server.HasExited) { return $null }
        try {
            return Invoke-RestMethod -Uri $url -TimeoutSec 10 -UseBasicParsing -ErrorAction Stop
        }
        catch {
            Start-Sleep -Milliseconds 300
        }
    }
    return $null
}

$pythonPath = Resolve-Python

if (-not (Test-Path -LiteralPath $logDirectory)) {
    New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
}

Write-Host "==> [1/3] starting backend on ${BindHost}:$Port"
$serverArgs = @('-m', 'uvicorn', 'app.main:app', '--host', $BindHost, '--port', "$Port")
try {
    $script:server = Start-Process -FilePath $pythonPath `
        -ArgumentList $serverArgs `
        -WorkingDirectory $root `
        -PassThru `
        -WindowStyle Hidden `
        -RedirectStandardOutput $script:logOut `
        -RedirectStandardError $script:logErr
}
catch {
    Fail "could not start the backend: $($_.Exception.Message)"
}

$health = Wait-Health
if (-not $health) {
    Fail "backend did not become healthy within ${HealthTimeoutSec}s (see log above)"
}
# Health carries ComfyUI reachability too: fail here so a skipped warmup/smoke cannot fake READY.
if (-not $health.comfy.reachable) {
    Fail "ComfyUI is unreachable: $($health.comfy.detail)"
}
Write-Host '    backend is healthy'

if (-not $SkipWarmup) {
    Write-Host '==> [2/3] warming up the checkpoint'
    & $pythonPath (Join-Path $root 'scripts\warmup.py')
    if ($LASTEXITCODE -ne 0) {
        Fail "warmup exited with code $LASTEXITCODE - fix the reason above and rerun"
    }
}
else {
    Write-Host '==> [2/3] warmup skipped (-SkipWarmup)'
}

if (-not $SkipSmoke) {
    Write-Host '==> [3/3] real-machine smoke test (pytest -m gpu)'
    & $pythonPath -m pytest (Join-Path $root 'tests\test_gpu_smoke.py') -m gpu -q
    if ($LASTEXITCODE -ne 0) {
        Fail "smoke test exited with code $LASTEXITCODE - the demo is not safe to start"
    }
}
else {
    Write-Host '==> [3/3] smoke test skipped (-SkipSmoke)'
}

$lanHint = if ($BindHost -eq '0.0.0.0') { 'LAN: http://<this-host>:' + $Port + '/' } else { '' }
Write-Host ''
Write-Host "DEMO READY: http://${localHost}:$Port/ $lanHint" -ForegroundColor Green

if ($NoWait) {
    Stop-DemoServer
    exit 0
}

Write-Host 'Server is running for the demo. Press Ctrl+C to stop.'
try {
    Wait-Process -Id $script:server.Id
}
finally {
    Stop-DemoServer
}




