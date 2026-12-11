# Dictator for Windows - o'rnatish / install
#
#   powershell -ExecutionPolicy Bypass -File install.ps1 [-Mode native|docker] [-NoProvision] [-NoShortcut]
#
# 1. uv (Python paket boshqaruvchisi) bo'lmasa, winget bilan o'rnatadi.
# 2. Python 3.12 muhitini va barcha bog'liqliklarni o'rnatadi (.venv).
# 3. Start menyusiga "Dictator" yorlig'ini qo'shadi.
# 4. Agentni tayyorlaydi: native - Hermes'ni %LOCALAPPDATA%\Dictator\hermes ga o'rnatadi;
#    docker - dictator-agent va dictator-relay tasvirlarini quradi (Docker Desktop kerak).
[CmdletBinding()]
param(
    [ValidateSet('native', 'docker')][string]$Mode = 'native',
    [switch]$NoProvision,
    [switch]$NoShortcut
)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$env:UV_SYSTEM_CERTS = '1'      # Windows sertifikatlar omboridan foydalanish (korporativ TLS tekshiruvi bo'lsa ham)
$env:UV_LINK_MODE = 'copy'

function Step($text) { Write-Host "`n==> $text" -ForegroundColor Cyan }

Step "uv tekshirilmoqda"
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) { throw "winget topilmadi; uv'ni https://docs.astral.sh/uv/ dan o'rnating" }
    winget install --id astral-sh.uv -e --accept-source-agreements --accept-package-agreements
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'User') + ';' + [Environment]::GetEnvironmentVariable('Path', 'Machine')
}
uv --version

Step "Python muhiti va bog'liqliklar"
Push-Location $root
try {
    uv python install 3.12
    # CUDA libraries (~1.5 GB) only on PCs with an NVIDIA driver; Whisper runs on the CPU otherwise
    $extras = @('--extra', 'all')
    if (Test-Path (Join-Path $env:SystemRoot 'System32\nvcuda.dll')) { $extras += @('--extra', 'cuda') }
    uv sync --locked @extras
} finally { Pop-Location }

$venv = Join-Path $root '.venv\Scripts'
if (-not $NoShortcut) {
    Step "Start menyusi yorlig'i"
    $lnk = Join-Path ([Environment]::GetFolderPath('Programs')) 'Dictator Local.lnk'
    $shell = New-Object -ComObject WScript.Shell
    $s = $shell.CreateShortcut($lnk)
    $s.TargetPath = Join-Path $venv 'dictator-app.exe'
    $s.WorkingDirectory = $root
    $s.Description = 'Dictator - AI agent for Windows and Telegram'
    $s.Save()
    Write-Host "Yaratildi: $lnk"
}

& (Join-Path $venv 'agent-harness.exe') config set runMode $Mode | Out-Null
if ($Mode -eq 'docker' -and -not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Warning "Docker Desktop topilmadi. https://www.docker.com/products/docker-desktop/ dan o'rnating yoki -Mode native ishlating."
    $NoProvision = $true
}
if (-not $NoProvision) {
    Step "Agent tayyorlanmoqda ($Mode) - birinchi marta 5-10 daqiqa"
    & (Join-Path $venv 'agent-harness.exe') provision --mode $Mode
}

Step "Tayyor"
Write-Host "Dictator'ni Start menyusidan oching yoki: $venv\dictator-app.exe"
Write-Host "Birinchi ochilishda Model sahifasida provayder va API kalitni kiriting."
