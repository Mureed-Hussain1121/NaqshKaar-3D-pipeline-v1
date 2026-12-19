# Every step that needs no person: fetch and judge pictures, cut the products out, check models, queue jobs.
#   powershell -ExecutionPolicy Bypass -File scripts\run.ps1                         the selected products
#   ... scripts\run.ps1 -Select D:\...\targets.txt                                   select the scraper's targets first
#   ... scripts\run.ps1 -Ids 12,15                                                   only these
# Stop it at any time; the next run carries on. About 35 seconds per new cut-out: close heavy programs first.
param([string]$Select, [int[]]$Ids = @(), [string]$Engine, [switch]$NoQueue)
. "$PSScriptRoot\common.ps1"
if (-not (Test-Path $python)) { throw 'Run scripts\start.ps1 once first.' }
$list = if ($Select) { (Resolve-Path $Select).Path }
Set-Location $backend
if ($list) { Invoke-Step 'select the products' { & $python -m naqshkaar_dashboard.cli select $list } }
$options = @('run') + $Ids
if ($Engine) { $options += '--engine', $Engine }
if ($NoQueue) { $options += '--no-queue' }
& $python -m naqshkaar_dashboard.cli @options
exit $LASTEXITCODE
