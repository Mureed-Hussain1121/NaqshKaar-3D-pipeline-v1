# Shared by the scripts in this folder.
$ErrorActionPreference = 'Stop'
$dashboard = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $dashboard 'backend'
$python = Join-Path $backend '.venv\Scripts\python.exe'

function Invoke-Step([string]$What, [scriptblock]$Run) {
    Write-Host "-- $What"
    & $Run
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE)" }
}

# npm packages: only when they are missing or the lock file is newer than the last install
function Install-Packages([string]$Folder, [string]$What) {
    $done = Join-Path $Folder 'node_modules\.package-lock.json'
    $lock = Join-Path $Folder 'package-lock.json'
    if ((Test-Path $done) -and (Get-Item $done).LastWriteTime -ge (Get-Item $lock).LastWriteTime) { return }
    Push-Location $Folder
    try { Invoke-Step $What { npm ci --no-audit --no-fund } } finally { Pop-Location }
}
