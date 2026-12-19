# First run and every later run on Windows, from any folder:
#   powershell -ExecutionPolicy Bypass -File scripts\start.ps1          only this computer
#   ... scripts\start.ps1 -Lan                                          a GPU worker on another computer can connect
#   ... scripts\start.ps1 -SetupOnly                                    prepare everything, do not start
# The scraper's database must be running (its own scripts\start.ps1). Safe to run again: an existing .env, database,
# picture or model is never replaced.
param([switch]$Lan, [switch]$SetupOnly, [int]$Port = 8100)
. "$PSScriptRoot\common.ps1"

if (-not (Get-Command node -ErrorAction SilentlyContinue)) { throw 'Install Node.js 20 or later first (https://nodejs.org).' }
Set-Location $backend
if (-not (Test-Path .env)) {
    Copy-Item .env.example .env
    $scraper = Join-Path $dashboard '..\..\Naqshkaar-Catalogue-Scapper-v1\.env'
    $line = if (Test-Path $scraper) { Select-String -Path $scraper -Pattern '^DATABASE_URL=' | Select-Object -First 1 }
    if ($line) {
        # a replacement function, so a $ in the password is taken as it is
        $text = [regex]::Replace((Get-Content .env -Raw), '(?m)^DATABASE_URL=.*$', [Text.RegularExpressions.MatchEvaluator] { param($m) $line.Line })
        [IO.File]::WriteAllText((Join-Path $backend '.env'), $text)
        Write-Host '-- created backend\.env with the scraper''s database address (not shown)'
    } else {
        throw 'Created backend\.env. Put the scraper''s DATABASE_URL in it, then run this again.'
    }
}
if (-not (Test-Path $python)) {
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        Invoke-Step 'create .venv' { uv venv --python 3.12 .venv }
    } else {
        Invoke-Step 'create .venv' { py -3 -m venv .venv }
    }
}
$stamp = Join-Path $backend '.venv\installed.txt'
$wanted = (Get-FileHash pyproject.toml).Hash
if (-not (Test-Path $stamp) -or (Get-Content $stamp -Raw).Trim() -ne $wanted) {
    $packages = @('-e', '.[dev]', '-e', '..\..\naqshkaar-catalogue-studio\generator')
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        Invoke-Step 'install Python packages' { uv pip install --python $python -q @packages }
    } else {
        Invoke-Step 'install Python packages' { & $python -m pip install -q @packages }
    }
    Set-Content $stamp $wanted
}
Install-Packages (Join-Path $dashboard 'webmodel') 'install the model tool'
Install-Packages (Join-Path $dashboard 'frontend') 'install the pages'

$built = Join-Path $dashboard 'frontend\dist\index.html'
$newest = Get-ChildItem (Join-Path $dashboard 'frontend\src'), (Join-Path $dashboard 'frontend\package-lock.json') -Recurse -File |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not (Test-Path $built) -or (Get-Item $built).LastWriteTime -lt $newest.LastWriteTime) {
    Push-Location (Join-Path $dashboard 'frontend')
    try { Invoke-Step 'build the pages' { npm run build --silent } } finally { Pop-Location }
}
Invoke-Step 'apply migrations (the scraper''s database must be running)' { & $python -m alembic upgrade head }
Invoke-Step 'engines' { & $python -m naqshkaar_dashboard.cli seed }
Invoke-Step 'the cut-out model (224 MB, once)' { & $python -m naqshkaar_dashboard.cli get-cutout-model }
Invoke-Step 'check' { & $python -m naqshkaar_dashboard.cli db-check }

if ($SetupOnly) { Write-Host "`nReady."; return }
$address = if ($Lan) { '0.0.0.0' } else { '127.0.0.1' }
Write-Host "`nOpen http://localhost:$Port   (Ctrl+C stops it)"
Write-Host 'No key yet? In another window:  backend\.venv\Scripts\naqshkaar-dashboard create-key "your name" --scope admin'
& $python -m naqshkaar_dashboard.cli serve --host $address --port $Port
