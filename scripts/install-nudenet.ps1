# 把 vendor/ 里的 ComfyUI-Nudenet fork 装进本机 ComfyUI。
# 用法（在仓库根）：
#   .\scripts\install-nudenet.ps1
#   .\scripts\install-nudenet.ps1 -ComfyRoot 'D:\...\ComfyUI'
# 装完必须重启 ComfyUI 才会加载新代码。

[CmdletBinding()]
param(
    [string]$ComfyRoot = 'E:\Comfy-Desktop\ComfyUI-Installs\Stable Diffusion\ComfyUI',
    [switch]$NoBackup
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$src = Join-Path $repoRoot 'vendor\ComfyUI-Nudenet'
$dst = Join-Path $ComfyRoot 'custom_nodes\ComfyUI-Nudenet'
$card = Join-Path $repoRoot 'assets\input\censored.jpg'
$comfyInput = 'E:\Comfy-Desktop\ComfyUI-Shared\input'

if (-not (Test-Path $src)) { throw "找不到部署源：$src" }
if (-not (Test-Path $ComfyRoot)) { throw "找不到 ComfyUI：$ComfyRoot" }

New-Item -ItemType Directory -Force -Path $dst | Out-Null

$nodePy = Join-Path $dst 'Nudenet.py'
if ((Test-Path $nodePy) -and -not $NoBackup) {
    $bak = Join-Path $dst 'Nudenet.py.bak'
    if (-not (Test-Path $bak)) {
        Copy-Item $nodePy $bak
        Write-Host "已备份原文件 -> $bak"
    }
}

foreach ($f in 'Nudenet.py', 'utils.py', '__init__.py', 'PATCH.md') {
    Copy-Item (Join-Path $src $f) (Join-Path $dst $f) -Force
    Write-Host ("已部署 {0}" -f $f)
}

# CENSORED 占位图：工作流的 LoadImage 节点依赖它
if (Test-Path $comfyInput) {
    $cardDst = Join-Path $comfyInput 'censored.jpg'
    if ((Test-Path $card) -and -not (Test-Path $cardDst)) {
        Copy-Item $card $cardDst
        Write-Host "已放入 CENSORED 占位图 -> $cardDst"
    }
}

$hash = (Get-FileHash $nodePy).Hash.Substring(0, 12)
Write-Host ""
Write-Host "完成。已安装 Nudenet.py sha256 前缀=$hash"
Write-Host "下一步：重启 ComfyUI（Comfy Desktop 里重启服务，或完全退出后重开）。"
Write-Host "验证：POST 一次工作流后 GET /history/<prompt_id>，outputs 里应出现 nudenet_verdict。"