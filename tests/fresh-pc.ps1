param(
    [string]$Repo = (Split-Path -Parent $PSScriptRoot),
    [string]$Remote = '',
    [int]$Port = 8823
)
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:TEMP ('fresh-pc-' + [guid]::NewGuid().ToString('N').Substring(0, 6))
New-Item -ItemType Directory -Force $root | Out-Null
$clone = Join-Path $root 'download'
$localAppData = Join-Path $root 'LocalAppData'
$empty = Join-Path $root 'empty-sources'
New-Item -ItemType Directory -Force $localAppData, $empty | Out-Null

Write-Host '== 1. clone the repo (simulates downloading from GitHub)'
$source = if ($Remote) { $Remote } else { 'file:///' + ($Repo -replace '\\', '/') }
& git clone --quiet --depth 1 $source $clone
if ($LASTEXITCODE -ne 0) { throw 'clone failed' }
$zip = Get-ChildItem (Join-Path $clone 'release') -Filter '*.zip' | ForEach-Object {
    $m = [regex]::Match($_.Name, '-(\d+)\.(\d+)\.(\d+)-win-x64\.zip$')
    [pscustomobject]@{ File = $_; Key = if ($m.Success) {
        [version]('{0}.{1}.{2}' -f $m.Groups[1].Value, $m.Groups[2].Value, $m.Groups[3].Value) } else { [version]'0.0.0' } }
} | Sort-Object Key | Select-Object -Last 1 -ExpandProperty File
Write-Host ('   ' + $zip.Name + '  ' + [math]::Round($zip.Length / 1MB, 1) + ' MB')

Write-Host '== 2. unpack into a clean folder'
$app = Join-Path $root 'app'
Expand-Archive -LiteralPath $zip.FullName -DestinationPath $root -Force
Move-Item (Join-Path $root 'LLMUsageDashboard') $app
$exe = Join-Path $app 'LLMUsageDashboard.exe'
if (-not (Test-Path $exe)) { throw 'exe missing' }
Write-Host ('   ' + $exe + '  v' + (Get-Item $exe).VersionInfo.FileVersion)

Write-Host '== 3. no Python, no Codex, no gateway db, no old data: start it'
$env:LOCALAPPDATA = $localAppData
$env:LLM_USAGE_CODEX_HOME = Join-Path $empty 'codex'
$env:LLM_USAGE_USTC_DB = Join-Path $empty 'usage.db'
$env:USTC_TOKEN_DSH_ROOT = Join-Path $empty 'dsh'
$proc = Start-Process -FilePath $exe -ArgumentList '--port', "$Port", '--no-open' -PassThru
$health = $null
for ($i = 0; $i -lt 90 -and -not $health; $i++) {
    Start-Sleep -Milliseconds 500
    try { $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/healthz" -TimeoutSec 3 } catch { }
}
if (-not $health) { throw "server did not start (pid $($proc.Id) alive: $([bool](Get-Process -Id $proc.Id -ErrorAction SilentlyContinue)))" }
Write-Host ('   /healthz ok=' + $health.ok)

Write-Host '== 4. API on an empty machine'
$summary = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/summary" -TimeoutSec 20
$overview = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/overview?hours=24&step=300&days=14" -TimeoutSec 20
Write-Host ('   summary ok=' + $summary.ok + '  source=' + $summary.source)
Write-Host ('   overview keys=' + (($overview.PSObject.Properties.Name) -join ','))
Write-Host ('   billing_seen=' + $overview.billing_seen + '  ustc.today.n=' + $overview.providers.ustc.today.n + '  codex.today.n=' + $overview.providers.codex.today.n)
Write-Host ('   collection.errors=' + ($overview.collection.errors | ConvertTo-Json -Compress))
Write-Host ('   short cells=' + $overview.short.cells + '  daily days=' + $overview.daily.Count)

Write-Host '== 5. static assets + data dir'
foreach ($path in '/', '/dashboard.js', '/dashboard.css') {
    $response = Invoke-WebRequest -Uri "http://127.0.0.1:$Port$path" -UseBasicParsing -TimeoutSec 10
    Write-Host ('   {0,-14} HTTP {1}  {2} bytes' -f $path, $response.StatusCode, $response.RawContentLength)
}
$dataDir = Join-Path $localAppData 'LLMUsageDashboard'
Write-Host ('   data dir exists=' + (Test-Path $dataDir) + '  ' + $dataDir)
Get-ChildItem $dataDir -ErrorAction SilentlyContinue | ForEach-Object { '     ' + $_.Name + '  ' + $_.Length }

Write-Host '== 6. log lines that matter'
$log = Join-Path $dataDir 'dashboard.log'
if (Test-Path $log) {
    Get-Content $log -Tail 4 | ForEach-Object { '   ' + $_ }
    $bad = @(Select-String -Path $log -Pattern 'ERROR|Traceback' -ErrorAction SilentlyContinue)
    Write-Host ('   error lines: ' + $bad.Count)
}

Write-Host '== 7. stop the test instance'
Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2
Write-Host ('   still alive=' + [bool](Get-Process -Id $proc.Id -ErrorAction SilentlyContinue))
Write-Host ('   temp root: ' + $root)
