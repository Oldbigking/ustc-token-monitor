# Install / uninstall the USTC token plugin into a DSH profile.
#
#   powershell -ExecutionPolicy Bypass -File install-plugin.ps1
#   powershell -ExecutionPolicy Bypass -File install-plugin.ps1 -Profile debug
#   powershell -ExecutionPolicy Bypass -File install-plugin.ps1 -Uninstall
#
# How it installs (and why):
#   The plugin is copied to  <profile>\local-plugins\dsh-plugin-ustc-token
#   and registered as a profile dependency through the DSH CLI
#       dsh plugin --profile <name> add file:./local-plugins/dsh-plugin-ustc-token
#   pnpm then puts it in node_modules as a declared dependency, so later plugin
#   operations (installing/removing other plugins) keep it.
#
#   Do NOT copy the plugin straight into node_modules: an undeclared folder is
#   moved to node_modules\.ignored by the next `pnpm install` in the profile
#   (this is what killed the badge on 2026-12-24 when other plugins were added).
#
# The profile entry must arrive through an `insert:` patch: a bare `- id: <new>`
# is treated as an override target and silently dropped when that id is unknown.
#
# NOTE: keep this file ASCII-only. Windows PowerShell 5.1 decodes .ps1 as ANSI
# when there is no BOM, so non-ASCII text here breaks the parser.
param(
    [string]$Profile = 'desktop',
    [string]$ProfileRoot = (Join-Path $env:USERPROFILE '.dsh\profiles'),
    [string]$DshCli = '',
    [switch]$Uninstall
)
$ErrorActionPreference = 'Stop'
$src = Join-Path $PSScriptRoot 'plugin'
$name = 'dsh-plugin-ustc-token'
$profileDir = Join-Path $ProfileRoot $Profile
$localRoot = Join-Path $profileDir 'local-plugins'
$copyDir = Join-Path $localRoot $name
$patch = Join-Path $profileDir 'cordis.patch.yml'

if (-not (Test-Path -LiteralPath $profileDir)) {
    throw "DSH profile not found: $profileDir  (start DSH once so it creates the profile, or pass -Profile <name>)"
}

function Find-DshCli {
    if ($DshCli) {
        if (Test-Path -LiteralPath $DshCli) { return $DshCli }
        throw "DSH CLI not found: $DshCli"
    }
    $cands = @()
    if ($env:DSH_CLI) { $cands += $env:DSH_CLI }
    $roots = @(
        'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall',
        'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall',
        'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall'
    )
    foreach ($root in $roots) {
        Get-ChildItem $root -ErrorAction SilentlyContinue | ForEach-Object {
            $p = Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue
            if ($p.DisplayName -match 'DeepSeek Harness' -and $p.InstallLocation) {
                $cands += (Join-Path $p.InstallLocation 'resources\runtime\cli\bin\dsh.cmd')
            }
        }
    }
    $cands += 'D:\DeepSeek Harness\resources\runtime\cli\bin\dsh.cmd'
    $cands += (Join-Path $env:LOCALAPPDATA 'Programs\DeepSeek Harness\resources\runtime\cli\bin\dsh.cmd')
    foreach ($c in $cands) {
        if ($c -and (Test-Path -LiteralPath $c)) { return $c }
    }
    $cmd = Get-Command dsh -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw 'DSH CLI (dsh.cmd) not found; pass -DshCli <path to dsh.cmd>'
}

function Invoke-DshPlugin {
    param([string[]]$Arguments)
    $cli = Find-DshCli
    Push-Location -LiteralPath $profileDir
    try {
        & $cli 'plugin' '--profile' $Profile @Arguments 2>&1 | ForEach-Object { Write-Host "  $_" }
        $code = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    return $code
}

# Edit ONLY our own entry in the `- insert:` list of cordis.patch.yml.
# Other entries in the same insert list (for example persistent-mode) must stay:
# an earlier version dropped the whole block and silently removed them.
function Update-Patch {
    param([string]$Path, [string]$Mode)   # Mode: install | uninstall
    $lines = New-Object System.Collections.Generic.List[string]
    if (Test-Path -LiteralPath $Path) {
        foreach ($l in [System.IO.File]::ReadAllLines($Path)) { $lines.Add($l) }
    }
    $ourIdx = -1
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match '^\s*-\s+id:\s*ustc-token-badge\s*$') { $ourIdx = $i; break }
    }
    if ($Mode -eq 'uninstall') {
        if ($ourIdx -ge 0) {
            $end = $ourIdx + 1
            while ($end -lt $lines.Count -and $lines[$end] -match '^[ \t]+' -and $lines[$end] -notmatch '^[ \t]*-\s') { $end++ }
            $lines.RemoveRange($ourIdx, $end - $ourIdx)
            for ($i = 0; $i -lt $lines.Count; $i++) {
                if ($lines[$i] -match '^- insert:\s*$') {
                    $j = $i + 1
                    while ($j -lt $lines.Count -and $lines[$j] -match '^[ \t]+' -and $lines[$j].Trim() -ne '') { $j++ }
                    if ($j -eq $i + 1) { $lines.RemoveAt($i) }
                    break
                }
            }
        } else {
            return
        }
    } elseif ($ourIdx -lt 0) {
        $insIdx = -1
        for ($i = 0; $i -lt $lines.Count; $i++) {
            if ($lines[$i] -match '^- insert:\s*$') { $insIdx = $i }
        }
        if ($insIdx -ge 0) {
            $end = $insIdx + 1
            while ($end -lt $lines.Count -and $lines[$end] -notmatch '^-\s') { $end++ }
            $ins = $end
            while ($ins -gt $insIdx + 1 -and $lines[$ins - 1].Trim() -eq '') { $ins-- }
            $indent = '    '
            for ($k = $insIdx + 1; $k -lt $ins; $k++) {
                if ($lines[$k] -match '^([ \t]+)-\s') { $indent = $Matches[1]; break }
            }
            $lines.InsertRange($ins, [string[]]@("$indent- id: ustc-token-badge", "$indent  name: dsh-plugin-ustc-token"))
        } else {
            while ($lines.Count -gt 0 -and $lines[$lines.Count - 1].Trim() -eq '') { $lines.RemoveAt($lines.Count - 1) }
            $lines.Add('')
            $lines.Add('- insert:')
            $lines.Add('    - id: ustc-token-badge')
            $lines.Add('      name: dsh-plugin-ustc-token')
        }
    } else {
        return
    }
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllLines($Path, $lines, $utf8)
}

if ($Uninstall) {
    try {
        $code = Invoke-DshPlugin -Arguments @('remove', $name)
        if ($code -ne 0) { Write-Host "[warn] dsh plugin remove exited with $code" }
    } catch {
        Write-Host ("[warn] dsh plugin remove failed: " + $_.Exception.Message)
    }
    Remove-Item -LiteralPath $copyDir -Recurse -Force -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $patch) { Update-Patch -Path $patch -Mode 'uninstall' }
    Write-Host "[ok] removed the profile dependency, local-plugins copy and the ustc-token entry"
    Write-Host "[ok] refresh the DSH window (Ctrl+R) and the badge disappears"
    exit 0
}

foreach ($f in 'package.json', 'lib\index.js', 'lib\client.js') {
    $p = Join-Path $src $f
    if (-not (Test-Path -LiteralPath $p)) { throw "incomplete repo, missing $p" }
}

New-Item -ItemType Directory -Force -Path (Join-Path $copyDir 'lib') | Out-Null
Copy-Item (Join-Path $src 'package.json') $copyDir -Force
Copy-Item (Join-Path $src 'lib\index.js') (Join-Path $copyDir 'lib') -Force
Copy-Item (Join-Path $src 'lib\client.js') (Join-Path $copyDir 'lib') -Force
Write-Host "[ok] copied plugin to $copyDir"

$code = Invoke-DshPlugin -Arguments @('add', "file:./local-plugins/$name")
if ($code -ne 0) { throw "dsh plugin add failed (exit $code); the plugin was NOT registered as a profile dependency" }
Write-Host "[ok] registered as a profile dependency: file:./local-plugins/$name"

Update-Patch -Path $patch -Mode 'install'
Write-Host "[ok] profile entry ensured as an insert patch: $patch"
Write-Host "[ok] the profile patch hot-loads; refresh the window (Ctrl+R) to see the badge"
