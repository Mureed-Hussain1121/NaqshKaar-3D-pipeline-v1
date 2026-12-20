# Every step that needs no person: fetch and judge pictures, cut the products out, check models, queue jobs.
#   powershell -ExecutionPolicy Bypass -File scripts\run.ps1                         the selected products
#   ... scripts\run.ps1 -Choose D:\...\candidates.json                                make the final list from the scraper's candidates
#   ... scripts\run.ps1 -Select D:\...\targets.txt                                   work on exactly the products in this list
#   ... scripts\run.ps1 -Ids 12,15                                                   only these
# Stop it at any time; the next run carries on. About 35 seconds per new cut-out: close heavy programs first.
param([string]$Choose, [string]$Select, [string]$Ids, [string]$Engine, [switch]$NoQueue)
. "$PSScriptRoot\common.ps1"
if (-not (Test-Path $python)) { throw 'Run scripts\start.ps1 once first.' }
if ($Choose -and $Select) { throw 'Give -Choose or -Select, not both.' }
$list = if ($Select) { (Resolve-Path $Select).Path }
$offer = if ($Choose) { (Resolve-Path $Choose).Path }
Set-Location $backend
if ($offer) { Invoke-Step 'choose the products by their pictures' { & $python -m naqshkaar_dashboard.cli choose $offer } }
if ($list) { Invoke-Step 'select the products' { & $python -m naqshkaar_dashboard.cli select $list } }
# text, not [int[]]: with -File PowerShell reads 12,15 as the number 1215
$numbers = @($Ids -split '[,\s]+' | Where-Object { $_ })
if ($numbers | Where-Object { $_ -notmatch '^\d+$' }) { throw "-Ids takes product ids, like 12,15 (not '$Ids')" }
$options = @('run') + $numbers
if ($Engine) { $options += '--engine', $Engine }
if ($NoQueue) { $options += '--no-queue' }
& $python -m naqshkaar_dashboard.cli @options
exit $LASTEXITCODE
