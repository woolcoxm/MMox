#requires -Version 7.0
<#
  Set up Mox from a clean checkout on Windows.
  Installs the local Python speech environment, Electron and the desktop runtime.
  Models download automatically on first launch; speech runs offline after that.
#>
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)

function Require-Command([string]$Name, [string]$Hint) {
  if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
    throw "Missing '$Name'. $Hint"
  }
}
Require-Command node 'Install Node.js 20+ first.'
Require-Command pnpm 'Install pnpm first: corepack enable'
Require-Command uv 'Install uv first: https://docs.astral.sh/uv/'

Write-Host '== Installing Python 3.12 ==' -ForegroundColor Cyan
uv python install 3.12
if (-not (Test-Path '.venv\Scripts\python.exe')) {
  uv venv --python 3.12 .venv
}

Write-Host '== Installing CUDA PyTorch ==' -ForegroundColor Cyan
uv pip install --python .venv\Scripts\python.exe `
  'torch==2.11.0+cu128' 'torchaudio==2.11.0+cu128' `
  --index-url https://download.pytorch.org/whl/cu128

Write-Host '== Installing speech, server and test packages ==' -ForegroundColor Cyan
uv pip install --python .venv\Scripts\python.exe -r requirements.txt

Write-Host '== Installing Electron ==' -ForegroundColor Cyan
pnpm install
# pnpm 12 does not run this package's install script by default.
if (-not (Test-Path 'node_modules\electron\dist\electron.exe')) {
  node node_modules\electron\install.js
}

if (-not (Test-Path '.env.local')) {
  Copy-Item '.env.example' '.env.local'
  Write-Host ''
  Write-Host 'Created .env.local from .env.example.' -ForegroundColor Yellow
  Write-Host 'Open it and set LLM_BASE_URL, LLM_MODEL and LLM_API_KEY before starting Mox.' -ForegroundColor Yellow
}

Write-Host ''
Write-Host 'Setup complete. Run: pnpm start' -ForegroundColor Green

