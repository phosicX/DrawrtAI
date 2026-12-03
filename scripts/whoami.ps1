#requires -Version 5.1
<#
.SYNOPSIS
    DrawrtAI 身份牌 / 环境自检。

.DESCRIPTION
    打印本机身份（来自 git config）、.env 里的 MEMBER / COMFY_BASE_URL，
    并真实探测 ComfyUI 是否可达。能力靠探测，不靠声明。

.EXAMPLE
    .\scripts\whoami.ps1
#>
[CmdletBinding()]
param(
    [string]$EnvFile
)

if (-not $EnvFile) {
    $scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
    $EnvFile = Join-Path $scriptDir '..\.env'
}

function Read-EnvValue {
    param([string]$Path, [string]$Key)
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    foreach ($line in Get-Content -LiteralPath $Path -ErrorAction SilentlyContinue) {
        if ($line -match ('^\s*' + [regex]::Escape($Key) + '\s*=\s*(.*)$')) {
            return $matches[1].Trim().Trim('"').Trim("'")
        }
    }
    return $null
}

$gitName = (git config user.name 2>$null)
$gitMail = (git config user.email 2>$null)
if (-not $gitName) { $gitName = '(unset)' }
if (-not $gitMail) { $gitMail = '(unset)' }

$member = Read-EnvValue -Path $EnvFile -Key 'MEMBER'
if (-not $member) { $member = '(unset)' }

$comfy = Read-EnvValue -Path $EnvFile -Key 'COMFY_BASE_URL'
if (-not $comfy) { $comfy = 'http://127.0.0.1:8188' }
$comfy = $comfy.TrimEnd('/')

$reachable = 'no'
$version = ''
try {
    $stats = Invoke-RestMethod -Uri "$comfy/system_stats" -TimeoutSec 5 -ErrorAction Stop
    $reachable = 'yes'
    $version = $stats.system.comfyui_version
} catch { }

$localComfy = Test-Path -LiteralPath 'E:\Comfy-Desktop\ComfyUI-Installs\Stable Diffusion\ComfyUI\main.py'

# ASCII-only output on purpose: avoids GBK console mojibake when piped or captured by an agent.
"member          : $member"
"git identity    : $gitName <$gitMail>"
"machine         : $($env:COMPUTERNAME)"
"env file        : $EnvFile"
"comfy base url  : $comfy"
"comfy reachable : $reachable$(if ($version) { " (v$version)" })"
"comfy installed : $localComfy"
