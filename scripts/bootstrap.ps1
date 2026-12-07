# One-command setup for the DrawrtAI backend (Windows PowerShell 5.1 / pwsh).
#
#   .\scripts\bootstrap.ps1
#
# Creates .venv when missing, installs runtime + dev dependencies from
# pyproject.toml, then prints the next steps. Machine addresses are NOT
# configured here: ComfyUI stays behind COMFY_BASE_URL in the repo-root .env.
#
# The file is ASCII on purpose: Windows PowerShell 5.1 misreads BOM-less UTF-8.

[CmdletBinding()]
param(
    [string]$Python = 'python'
)

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $root '.venv'
$venvPython = Join-Path $venv 'Scripts\python.exe'

function Assert-LastExitCode([string]$Step) {
    if ($LASTEXITCODE -ne 0) {
        throw "$Step failed (exit code $LASTEXITCODE)"
    }
}

if (-not (Test-Path $venvPython)) {
    Write-Host "==> creating .venv with $Python"
    & $Python -m venv $venv
    Assert-LastExitCode 'create .venv'
}

Push-Location $root
try {
    Write-Host '==> upgrading pip'
    & $venvPython -m pip install --disable-pip-version-check --upgrade pip
    Assert-LastExitCode 'upgrade pip'

    Write-Host '==> installing runtime + dev dependencies (pyproject.toml)'
    & $venvPython -m pip install --disable-pip-version-check -e '.[dev]'
    Assert-LastExitCode 'install dependencies'
} finally {
    Pop-Location
}

Write-Host '==> self check'
& $venvPython -c "import fastapi, httpx, pydantic, uvicorn, PIL; print('runtime deps ok')"
Assert-LastExitCode 'runtime deps self check'
& $venvPython -c "import mypy, pytest, ruff; print('dev deps ok')"
Assert-LastExitCode 'dev deps self check'

Write-Host ''
Write-Host 'Dependencies installed. Next:'
Write-Host '  Copy-Item .env.example .env    # first time: COMFY_BASE_URL / MEMBER / cloud keys'
Write-Host '  .\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000'
Write-Host '  .\.venv\Scripts\python.exe -m pytest'