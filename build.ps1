param(
    [Parameter(Mandatory=$true)][string]$OutputDir,
    [string]$Python = "python",
    [string]$BuildEnv,
    [switch]$Offline
)
$ErrorActionPreference = "Stop"
$OutputDir = [IO.Path]::GetFullPath($OutputDir)
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
if (-not $BuildEnv) { $BuildEnv = Join-Path $OutputDir ".build-venv" }
$BuildEnv = [IO.Path]::GetFullPath($BuildEnv)
$venvPython = Join-Path $BuildEnv "Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPython)) {
    & $Python -m venv $BuildEnv
    if ($LASTEXITCODE -ne 0) { throw "Virtual environment creation failed." }
}
& $venvPython -c "import sys,struct; assert sys.version_info[:2]==(3,13) and struct.calcsize('P')==8"
if ($LASTEXITCODE -ne 0) { throw "Build requires Windows Python 3.13 x64." }
$requirements = Join-Path $PSScriptRoot "packaging\requirements-build.txt"
if (-not $Offline) {
    & $venvPython -m pip install -r $requirements
    if ($LASTEXITCODE -ne 0) { throw "Build dependency installation failed." }
}
& $venvPython -c "from importlib.metadata import version; from pathlib import Path; import sys; assert all(version(k)==v for k,v in (line.split('==') for line in Path(sys.argv[1]).read_text().splitlines() if line))" $requirements
if ($LASTEXITCODE -ne 0) { throw "The build environment does not match the pinned dependencies." }
$stamp = [guid]::NewGuid().ToString("N")
$staging = Join-Path $OutputDir ".staging-$stamp"
New-Item -ItemType Directory -Path $staging | Out-Null
Push-Location $PSScriptRoot
try {
    $dist = Join-Path $staging "dist"
    & $venvPython -m PyInstaller --noconfirm --clean --distpath $dist --workpath (Join-Path $staging "build") LLMUsageDashboard.spec
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }
    $app = Join-Path $dist "LLMUsageDashboard"
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot "packaging\QUICKSTART.md") -Destination $app
    $versionFile = Get-Content -LiteralPath (Join-Path $PSScriptRoot "packaging\version.txt") -Raw
    if ($versionFile -notmatch 'filevers=\((\d+),\s*(\d+),\s*(\d+)') { throw "Cannot read version from packaging\version.txt." }
    $version = "$($Matches[1]).$($Matches[2]).$($Matches[3])"
    $archive = Join-Path $staging "LLMUsageDashboard-$version-win-x64.zip"
    Compress-Archive -LiteralPath $app -DestinationPath $archive -CompressionLevel Optimal
    $release = Join-Path $OutputDir (Split-Path $archive -Leaf)
    Move-Item -LiteralPath $archive -Destination $release -Force
    Get-Item -LiteralPath $release | Select-Object Name,Length
    Write-Output ("SHA256  {0}" -f (Get-FileHash -LiteralPath $release -Algorithm SHA256).Hash)
} finally {
    Pop-Location
    # Cleanup failure (locked venv files) must not turn a good build into exit 1.
    # Keep this file ASCII-only: Windows PowerShell 5.1 reads .ps1 without a BOM as ANSI.
    try {
        $resolved = (Resolve-Path -LiteralPath $staging -ErrorAction Stop).Path
        if ($resolved.StartsWith($OutputDir.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase) -and
            (Split-Path $resolved -Leaf) -eq ".staging-$stamp") {
            Remove-Item -LiteralPath $resolved -Recurse -Force -ErrorAction Stop
        }
    } catch {
        Write-Warning "Staging cleanup skipped: $($_.Exception.Message)"
    }
}
