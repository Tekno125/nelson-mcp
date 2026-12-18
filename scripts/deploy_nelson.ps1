#Requires -Version 5.1
<#
.SYNOPSIS
    Build and deploy Nelson into a LibreOffice profile — safely.

.DESCRIPTION
    Default target is a throwaway dev profile
    (%TEMP%\lo_dev_profile). The live user profile
    (%APPDATA%\LibreOffice\4) is only touched with the explicit -Live
    switch (plus a typed confirmation unless -Yes is given).

    Safety rules enforced here, after a deploy once wiped a user's
    extensions and settings:
      * Back up the target profile and record the installed extension
        identifiers BEFORE changing anything.
      * Abort if a running LibreOffice uses a different profile, or if
        more than one profile is running (ambiguous — never guess).
      * Close LibreOffice gently (CloseMainWindow); force-kill only
        after 30s AND only once the backup succeeded.
      * Remove only the Nelson extension
        (unopkg remove org.extension.nelson) and only Nelson's own
        extracted cache directory. The shared `extensions` folder and
        the rest of `uno_packages\cache` are never wiped.
      * Start LibreOffice with NELSON_SET_CONFIG cleared — permanent
        settings belong in Options / the registry, not in a transient
        environment override that silently overwrites them.

.EXAMPLE
    .\scripts\deploy_nelson.ps1              # dev profile (default)
    .\scripts\deploy_nelson.ps1 -DryRun      # print the plan, change nothing
    .\scripts\deploy_nelson.ps1 -Live        # live profile (asks first)
    .\scripts\deploy_nelson.ps1 -Live -Yes   # live profile, no prompt (agents)
    .\scripts\deploy_nelson.ps1 -NoStart     # install only, do not launch LO
#>

[CmdletBinding()]
param(
    [switch]$Live,
    [string]$ProfileDir = "",
    [string]$LOProgramDir = "",
    [switch]$NoStart,
    [switch]$Yes,
    [switch]$DryRun,
    [switch]$Help
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ($Help) {
    Get-Help $MyInvocation.MyCommand.Path -Detailed
    exit 0
}

$ExtensionId = "org.extension.nelson"
$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$OxtFile     = Join-Path $ProjectRoot "build\nelson.oxt"

function Write-Step { param([string]$T) Write-Host "[*] $T" }
function Write-OK   { param([string]$T) Write-Host "[OK] $T" }
function Write-Warn { param([string]$T) Write-Host "[!!] $T" -ForegroundColor Yellow }
function Write-Err  { param([string]$T) Write-Host "[X] $T" -ForegroundColor Red }

function ConvertTo-FileUri {
    param([string]$Path)
    return "file:///" + ($Path -replace '\\', '/')
}

function Normalize-PathKey {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { return "" }
    return [IO.Path]::GetFullPath($Path).TrimEnd('\', '/').ToLowerInvariant()
}

function Find-LOProgramDir {
    if ($LOProgramDir) { return $LOProgramDir }
    foreach ($candidate in @(
        "${env:ProgramFiles}\LibreOffice\program",
        "${env:ProgramFiles(x86)}\LibreOffice\program",
        "C:\Program Files\LibreOffice\program",
        "C:\Program Files (x86)\LibreOffice\program",
        "D:\Program Files\LibreOffice\program"
    )) {
        if ($candidate -and (Test-Path (Join-Path $candidate "soffice.exe"))) {
            return $candidate
        }
    }
    $cmd = Get-Command soffice -ErrorAction SilentlyContinue
    if ($cmd) { return Split-Path $cmd.Source }
    throw "LibreOffice program directory not found (pass -LOProgramDir)."
}

# --- Resolve the target profile -------------------------------------------

$MainRoot = Join-Path $env:APPDATA "LibreOffice\4"
if ($ProfileDir) {
    $InstallRoot = [IO.Path]::GetFullPath($ProfileDir)
} elseif ($Live) {
    $InstallRoot = $MainRoot
} else {
    # LOCALAPPDATA (long path) rather than %TEMP% (8.3 short name), so the
    # profile comparison against a running instance cannot mismatch.
    $InstallRoot = Join-Path $env:LOCALAPPDATA "Temp\lo_dev_profile"
}
$InstallRoot = $InstallRoot.TrimEnd('\', '/')
$UserDir = Join-Path $InstallRoot "user"
$ProfileUri = ConvertTo-FileUri $InstallRoot

if ((Normalize-PathKey $InstallRoot) -eq (Normalize-PathKey $MainRoot) -and -not $Live) {
    throw "Target is the LIVE profile ($MainRoot) but -Live was not given. Refusing."
}
if ($Live) {
    Write-Warn "Target: LIVE profile $InstallRoot"
    if (-not $Yes -and -not $DryRun) {
        $answer = Read-Host "Type LIVE to deploy into your real LibreOffice profile"
        if ($answer -cne "LIVE") { throw "Aborted: confirmation not given." }
    }
} else {
    Write-Step "Target: dev profile $InstallRoot"
}

$ProgramDir = Find-LOProgramDir
$Unopkg = Join-Path $ProgramDir "unopkg.com"
if (-not (Test-Path $Unopkg)) { $Unopkg = Join-Path $ProgramDir "unopkg.exe" }
if (-not (Test-Path $Unopkg)) { throw "unopkg not found in $ProgramDir" }
$Soffice = Join-Path $ProgramDir "soffice.exe"

# --- Detect running LibreOffice profiles ----------------------------------

function Get-RunningProfiles {
    $seen = @{}
    $procs = @(Get-CimInstance Win32_Process -Filter "name='soffice.bin' OR name='soffice.exe'" -ErrorAction SilentlyContinue)
    foreach ($proc in $procs) {
        $root = $MainRoot
        if ($proc.CommandLine -match 'UserInstallation=file:///?/?/?([^"\s]+)') {
            $raw = $Matches[1] -replace '/', '\'
            try { $root = [IO.Path]::GetFullPath($raw) } catch { $root = $raw }
        }
        $seen[(Normalize-PathKey $root)] = $root
    }
    return @($seen.Values)
}

$running = @(Get-RunningProfiles)
if ($running.Count -gt 1) {
    throw "Ambiguous: multiple LibreOffice profiles are running ($($running -join ', ')). Close them all first."
}
$runningRoot = if ($running.Count -eq 1) { $running[0] } else { $null }
if ($runningRoot -and (Normalize-PathKey $runningRoot) -ne (Normalize-PathKey $InstallRoot)) {
    if ($DryRun) {
        Write-Warn "DryRun: a different profile is running ($runningRoot); a real run would abort here."
    } else {
        throw "LibreOffice is running with a different profile ($runningRoot). Close it (or deploy to that profile) — never guess."
    }
}

# --- Plan ------------------------------------------------------------------

$BackupDir = if ($Live) {
    Join-Path ([Environment]::GetFolderPath('MyDocuments')) ("LO-profile-backup-" + (Get-Date -Format 'yyyyMMdd-HHmmss'))
} else {
    Join-Path $env:LOCALAPPDATA ("Temp\lo_dev_profile-backup-" + (Get-Date -Format 'yyyyMMdd-HHmmss'))
}

if ($DryRun) {
    Write-Host ""
    Write-Step "DRY RUN — nothing will be changed."
    Write-Host "    Profile:   $InstallRoot  (user dir: $UserDir)"
    Write-Host "    Backup to: $BackupDir"
    Write-Host "    Then: build .oxt, gently close LO (force only after 30s + backup),"
    Write-Host "          unopkg remove $ExtensionId, delete only Nelson's cache dir,"
    Write-Host "          unopkg add -f, verify other extensions survived, start LO"
    Write-Host "          with NELSON_SET_CONFIG cleared."
    exit 0
}

# --- Backup -----------------------------------------------------------------

$backupOk = $false
if (Test-Path $UserDir) {
    Write-Step "Backing up profile to $BackupDir"
    New-Item -ItemType Directory -Path $BackupDir -Force | Out-Null
    robocopy $UserDir $BackupDir /E /COPY:DAT /R:1 /W:1 /XF *.lock /NFL /NDL /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "Profile backup failed (robocopy exit $LASTEXITCODE). Aborting before touching anything." }
    $backupOk = $true
    Write-OK "Backup done"
} else {
    Write-Warn "Profile user dir does not exist yet ($UserDir); nothing to back up."
    $backupOk = $true   # nothing to lose
}

function Get-ExtensionIds {
    $list = & $Unopkg list "-env:UserInstallation=$ProfileUri" 2>&1 | Out-String
    $ids = @()
    foreach ($line in ($list -split "`r?`n")) {
        if ($line -match '^\s*Identifier:\s*(\S+)') { $ids += $Matches[1] }
    }
    return $ids
}

$idsBefore = @(Get-ExtensionIds)
$idsBefore | Out-File -FilePath (Join-Path $BackupDir "extensions-before.txt") -Encoding utf8 -ErrorAction SilentlyContinue
Write-Step "Extensions before: $($idsBefore -join ', ')"

# --- Build ------------------------------------------------------------------

Write-Step "Building nelson.oxt"
Push-Location $ProjectRoot
try {
    & python (Join-Path $ScriptDir "generate_manifest.py")
    if ($LASTEXITCODE -ne 0) { throw "generate_manifest.py failed" }
    & python (Join-Path $ScriptDir "build_oxt.py") --output $OxtFile
    if ($LASTEXITCODE -ne 0) { throw "build_oxt.py failed" }
} finally { Pop-Location }
if (-not (Test-Path $OxtFile)) { throw "Build did not produce $OxtFile" }
Write-OK "Built $OxtFile"

# --- Close LibreOffice gently ----------------------------------------------

function Stop-LibreOfficeGently {
    $procs = @(Get-Process -Name "soffice.bin", "soffice" -ErrorAction SilentlyContinue)
    if (-not $procs.Count) { return }
    Write-Step "Closing LibreOffice gently"
    foreach ($p in $procs) { try { $p.CloseMainWindow() | Out-Null } catch { } }
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline) {
        if (-not (Get-Process -Name "soffice.bin" -ErrorAction SilentlyContinue)) { return }
        Start-Sleep -Seconds 2
    }
    if (-not $script:backupOk) { throw "LibreOffice still running and backup did not succeed — refusing to force-kill." }
    Write-Warn "Still running after 30s; force-closing (backup is done)."
    Get-Process -Name "soffice.bin", "soffice" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 3
}
Stop-LibreOfficeGently

# --- Remove only Nelson -----------------------------------------------------

Write-Step "Removing $ExtensionId (only Nelson)"
& $Unopkg remove $ExtensionId "-env:UserInstallation=$ProfileUri" 2>&1 | Out-String | Write-Host
if ($LASTEXITCODE -ne 0) {
    Write-Warn "unopkg remove returned $LASTEXITCODE (not installed yet is fine)"
}
Start-Sleep -Seconds 1

# Delete only Nelson's extracted cache dirs — never the shared cache.
$packagesDir = Join-Path $UserDir "uno_packages\cache\uno_packages"
if (Test-Path $packagesDir) {
    Get-ChildItem $packagesDir -Directory -ErrorAction SilentlyContinue | ForEach-Object {
        $oxtDir = Join-Path $_.FullName "nelson.oxt"
        if (Test-Path $oxtDir) {
            Write-Step "Removing stale Nelson cache dir: $($_.FullName)"
            Remove-Item $_.FullName -Recurse -Force
        }
    }
}

Write-Step "Installing new build"
& $Unopkg add -f $OxtFile "-env:UserInstallation=$ProfileUri" 2>&1 | Out-String | Write-Host
if ($LASTEXITCODE -ne 0) { throw "unopkg add failed (exit $LASTEXITCODE)" }
Write-OK "Installed"

# --- Verify other extensions survived ---------------------------------------

$idsAfter = @(Get-ExtensionIds)
$lost = @($idsBefore | Where-Object { $_ -ne $ExtensionId -and $_ -notin $idsAfter })
if ($lost.Count) {
    Write-Err "Extensions lost during deploy: $($lost -join ', '). Backup: $BackupDir"
    throw "Other extensions disappeared — see backup above."
}
if ($ExtensionId -notin $idsAfter) {
    Write-Warn "Nelson not shown by unopkg list yet (LO may register it on start)."
} else {
    Write-OK "Verified: Nelson present, $($idsBefore.Count) pre-existing extension(s) intact"
}

# --- Start LibreOffice (without NELSON_SET_CONFIG) ---------------------------

if (-not $NoStart) {
    $savedEnv = $env:NELSON_SET_CONFIG
    Remove-Item Env:\NELSON_SET_CONFIG -ErrorAction SilentlyContinue
    try {
        if ($Live) {
            Start-Process -FilePath $Soffice -ArgumentList "--norestore", "--writer"
        } else {
            Start-Process -FilePath $Soffice -ArgumentList "-env:UserInstallation=$ProfileUri", "--norestore", "--writer"
        }
    } finally {
        if ($null -ne $savedEnv) { $env:NELSON_SET_CONFIG = $savedEnv }
    }
    Write-OK "LibreOffice started (NELSON_SET_CONFIG cleared for this launch)"
    Start-Sleep -Seconds 12
    try {
        $health = Invoke-RestMethod -Uri 'http://localhost:8766/health' -TimeoutSec 5
        Write-OK "health=$($health.status)"
    } catch {
        Write-Warn "Health check not answering yet on :8766 (dev profile may use another port): $($_.Exception.Message)"
    }
}

Write-Host ""
Write-OK "Deploy complete. Backup: $BackupDir"
Write-Host "    Extensions before: $(Join-Path $BackupDir 'extensions-before.txt')"
