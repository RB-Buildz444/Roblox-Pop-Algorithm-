<#
Collector video learning, local Windows runner.

Why local: YouTube blocks GitHub Actions servers (run #3 on
2026-12-15: every caption/storyboard fetch came back HTTP 403/429,
0 transcripts, 0 frames). A home connection is not blocked, so the
weekly run happens on Kyle's PC instead. The GitHub workflow is
manual-only now.

Normally started by double-clicking Run-Video-Learning-Local.bat in
the repo root, or weekly by the "Collector Video Learning" scheduled
task (Install-Video-Learning-Schedule.bat). Safe to re-run: empty
videos retry, cached videos are skipped, and results are committed
and pushed only when the two report files changed.
#>
param(
    [switch]$InstallSchedule,
    [switch]$RemoveSchedule
)

$ErrorActionPreference = 'Continue'
$RepoUrl = 'https://github.com/RB-Buildz444/Roblox-Pop-Algorithm-.git'
$CloneDir = Join-Path $env:USERPROFILE 'Roblox-Pop-Algorithm-'
$ReportFiles = @(
    'data/observations/reports/video-learning.json',
    'data/observations/reports/video-learning.md'
)
$TaskName = 'Collector Video Learning'
$script:TranscriptStarted = $false

function Say($Message) {
    Write-Host ''
    Write-Host "== $Message"
}

function Fail($Message) {
    Write-Host ''
    Write-Host "STOPPED: $Message" -ForegroundColor Red
    Write-Host 'Nothing was deleted. Fix the problem above and run this again.'
    if ($script:TranscriptStarted) { Stop-Transcript | Out-Null }
    exit 1
}

function Refresh-Path {
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    $extra = @(
        "$env:ProgramFiles\Git\cmd",
        "$env:LOCALAPPDATA\Microsoft\WinGet\Links",
        "$env:USERPROFILE\.deno\bin",
        "$env:LOCALAPPDATA\Programs\Ollama"
    ) -join ';'
    $env:Path = "$machine;$user;$extra"
}

function Test-Tool($Name) {
    Refresh-Path
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

function Ensure-Tool($Name, $WingetId, $WhatFor) {
    if (Test-Tool $Name) {
        Write-Host "  $Name : found"
        return
    }
    Write-Host "  $Name : missing ($WhatFor)"
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Fail "$Name is not installed and winget is not available to install it. Install $Name yourself (winget package id: $WingetId), then run this again."
    }
    Write-Host "  Installing $Name with winget ($WingetId). This can take a few minutes..."
    & winget install --id $WingetId -e --accept-source-agreements --accept-package-agreements
    if (-not (Test-Tool $Name)) {
        Fail "$Name still cannot be found after the winget install. Close this window, open a new one, and run this again. If it still fails, install $Name yourself (winget package id: $WingetId)."
    }
    Write-Host "  $Name : installed"
}

function Test-Python {
    # The Microsoft Store stub named python.exe opens the Store instead
    # of running Python, so require a real version string and reject
    # the WindowsApps path.
    Refresh-Path
    foreach ($candidate in @('py', 'python')) {
        $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        if ($cmd.Source -like '*\WindowsApps\*') { continue }
        if ($candidate -eq 'py') {
            $version = & py -3 --version 2>&1 | Out-String
            if ($version -match 'Python 3\.') { return @('py', '-3') }
        } else {
            $version = & python --version 2>&1 | Out-String
            if ($version -match 'Python 3\.') { return @('python') }
        }
    }
    return $null
}

function Ensure-Python {
    $python = Test-Python
    if ($python) {
        Write-Host "  python : found ($($python -join ' '))"
        return $python
    }
    Write-Host '  python : missing (runs the Collector code)'
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Fail 'Python is not installed and winget is not available to install it. Install Python 3.12 yourself (winget package id: Python.Python.3.12), tick "Add python.exe to PATH" in its installer, then run this again.'
    }
    Write-Host '  Installing Python 3.12 with winget. This can take a few minutes...'
    & winget install --id Python.Python.3.12 -e --accept-source-agreements --accept-package-agreements
    $python = Test-Python
    if (-not $python) {
        Fail 'Python still cannot be found after the winget install. Close this window, open a new one, and run this again.'
    }
    Write-Host '  python : installed'
    return $python
}

function Resolve-Repo {
    # The folder this script lives in (tools\..) when it is a real git
    # clone; otherwise (for example a downloaded ZIP with no .git) a
    # clone under the user profile, created on first use.
    $scriptRepo = Split-Path $PSScriptRoot -Parent
    if ((Test-Path (Join-Path $scriptRepo '.git')) -and
        (Test-Path (Join-Path $scriptRepo 'video_learning.py'))) {
        return $scriptRepo
    }
    if (Test-Path (Join-Path $CloneDir '.git')) {
        return $CloneDir
    }
    if ((Test-Path $CloneDir) -and
        (Get-ChildItem $CloneDir -Force | Select-Object -First 1)) {
        Fail "The folder $CloneDir already exists but is not a Collector clone. Move or rename that folder, then run this again."
    }
    Say "Downloading the Collector into $CloneDir (first run only)"
    & git clone $RepoUrl $CloneDir
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path (Join-Path $CloneDir '.git'))) {
        Fail 'Downloading the Collector failed. Check the internet connection and run this again.'
    }
    return $CloneDir
}

function Invoke-Git($Arguments) {
    $output = & git @Arguments 2>&1 | ForEach-Object { "$_" }
    return @{ Output = ($output -join "`n"); Code = $LASTEXITCODE }
}

# ---------------------------------------------------------------- schedule

if ($RemoveSchedule) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($existing) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "Removed the weekly scheduled task '$TaskName'."
        Write-Host 'Video learning will now only run when you double-click Run-Video-Learning-Local.bat.'
    } else {
        Write-Host "No scheduled task named '$TaskName' was found. Nothing to remove."
    }
    exit 0
}

# ------------------------------------------------------------------- tools

Say 'Checking the tools video learning needs'
Ensure-Tool 'git' 'Git.Git' 'downloads the Collector and pushes results'
$PythonCmd = Ensure-Python
# Vision/frame tagging is ON HOLD (Kyle, 2026-12-15): transcript-first
# runs need no ffmpeg, no Ollama and no model download, and do not
# touch the GPU. Set COLLECTOR_VIDEO_VISION=1 to restore frame tagging.
$VisionOn = ($env:COLLECTOR_VIDEO_VISION -eq '1')
if ($VisionOn) {
    Ensure-Tool 'ffmpeg' 'Gyan.FFmpeg' 'cuts storyboard frames'
}
Ensure-Tool 'deno' 'DenoLand.Deno' 'JavaScript runtime yt-dlp needs for YouTube'
if ($VisionOn) {
    Ensure-Tool 'ollama' 'Ollama.Ollama' 'runs the vision model that tags frames'
} else {
    Write-Host '  vision : OFF (on hold) - transcripts only, GPU untouched, no model download'
}

$Repo = Resolve-Repo
Set-Location $Repo
Write-Host "Collector folder: $Repo"

$LogFile = Join-Path $Repo 'video-learning-local.log'
try {
    Start-Transcript -Path $LogFile -Append | Out-Null
    $script:TranscriptStarted = $true
} catch {
    Write-Host "(Could not start the log file $LogFile; continuing without it.)"
}

if ($InstallSchedule) {
    Say 'Setting up the weekly schedule'
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' `
        -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$Repo\tools\local_video_learning.ps1`"" `
        -WorkingDirectory $Repo
    $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday -At '09:00'
    # StartWhenAvailable = catch up after a missed Monday (PC off) as
    # soon as the PC is next on. Batteries allowed: it is a laptop.
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit (New-TimeSpan -Hours 2)
    Register-ScheduledTask -TaskName $TaskName -Action $action `
        -Trigger $trigger -Settings $settings -Force | Out-Null
    Write-Host "Done. '$TaskName' will run every Monday at 9:00 AM when the PC is on,"
    Write-Host 'and catch up later if the PC was off. It uses this folder:'
    Write-Host "  $Repo"
    Write-Host 'To stop the weekly run, double-click Remove-Video-Learning-Schedule.bat.'
    if ($script:TranscriptStarted) { Stop-Transcript | Out-Null }
    exit 0
}

# ------------------------------------------------------------- update repo

Say 'Updating the Collector from GitHub'
$branch = (Invoke-Git @('rev-parse', '--abbrev-ref', 'HEAD')).Output.Trim()
if ($branch -ne 'main') {
    Fail "This Collector folder is on branch '$branch', not 'main'. Video learning only runs on main so results land in the right place."
}

# Commit identity + credential helper, repo-local, only if unset.
# Push sign-in is Git Credential Manager's browser window; this script
# never sees or stores a token or password.
if (-not (Invoke-Git @('config', 'user.name')).Output.Trim()) {
    & git config user.name 'RB-Buildz444' | Out-Null
}
if (-not (Invoke-Git @('config', 'user.email')).Output.Trim()) {
    & git config user.email 'RB-Buildz444@users.noreply.github.com' | Out-Null
}
if (-not (Invoke-Git @('config', 'credential.helper')).Output.Trim()) {
    & git config credential.helper 'manager' | Out-Null
}

$dirty = (Invoke-Git @('status', '--porcelain')).Output
$dirtyFiles = @()
if ($dirty.Trim()) {
    $dirtyFiles = $dirty -split "`n" | ForEach-Object { $_.Substring(3).Trim() }
}
$unrelated = @($dirtyFiles | Where-Object { $ReportFiles -notcontains $_ })
if ($unrelated.Count -gt 0) {
    Write-Host 'This folder has changes video learning did not make:'
    $unrelated | ForEach-Object { Write-Host "  $_" }
    Fail 'Refusing to touch those files. Commit, move, or undo them yourself, then run this again. (Nothing was stashed or deleted.)'
}
if ($dirtyFiles.Count -gt 0) {
    # Only the two generated report files: leftovers from an earlier
    # local run whose push did not finish. Commit them so the update
    # below can proceed; they push together with this run's results.
    Write-Host 'Found report changes from an earlier local run; committing them first.'
    & git add -- $ReportFiles
    & git commit -m "Video learning (local): $(Get-Date -Format 'yyyy-MM-dd')"
}

$pull = Invoke-Git @('pull', '--rebase')
Write-Host $pull.Output
if ($pull.Code -ne 0) {
    Fail 'Updating from GitHub failed (see above). If it asks you to sign in, run this again and complete the browser sign-in window.'
}

# ------------------------------------------------------------ python / yt-dlp

Say 'Preparing Python and the YouTube downloader'
$VenvPython = Join-Path $Repo '.venv-video\Scripts\python.exe'
if (-not (Test-Path $VenvPython)) {
    Write-Host 'Creating the local Python environment (.venv-video, first run only)...'
    $venvArgs = @()
    if ($PythonCmd.Count -gt 1) { $venvArgs = $PythonCmd[1..($PythonCmd.Count - 1)] }
    & $PythonCmd[0] @venvArgs -m venv (Join-Path $Repo '.venv-video')
    if (-not (Test-Path $VenvPython)) {
        Fail 'Creating the Python environment failed. Run this again; if it keeps failing, reinstall Python 3.12.'
    }
}
$ytVersion = & $VenvPython -m yt_dlp --version 2>&1 | Out-String
# curl-cffi extra = browser impersonation (removes the "no
# impersonate target is available" warning); bgutil plugin = PO
# tokens for the subtitle clients YouTube gates behind them.
$extrasCheck = & $VenvPython -c "import curl_cffi, yt_dlp_plugins" 2>&1 | Out-String
if ($ytVersion.Trim() -ne '2026.12.12' -or $LASTEXITCODE -ne 0) {
    Write-Host 'Installing yt-dlp (the YouTube caption/frame downloader)...'
    & $VenvPython -m pip install 'yt-dlp[default,curl-cffi]==2026.12.12' 'bgutil-ytdlp-pot-provider==1.3.0'
    $ytVersion = & $VenvPython -m yt_dlp --version 2>&1 | Out-String
    if ($ytVersion.Trim() -ne '2026.12.12') {
        Fail 'Installing yt-dlp failed (see above). Check the internet connection and run this again.'
    }
}
Write-Host "  yt-dlp : $($ytVersion.Trim())"

# ------------------------------------------------------- PO-token provider
# Script mode (no server process to babysit): clone the pinned
# provider into .bgutil-pot-provider (gitignored), install its JS
# dependencies with deno, and point yt-dlp at it via
# COLLECTOR_POT_SERVER_HOME. Fail-soft: any problem here only means
# transcripts may stay blocked this run.
Say 'Preparing the YouTube PO-token provider'
$PotHome = Join-Path $Repo '.bgutil-pot-provider'
$PotServer = Join-Path $PotHome 'server'
$env:COLLECTOR_POT_SERVER_HOME = $null
try {
    if (-not (Test-Path (Join-Path $PotServer 'node_modules'))) {
        Write-Host 'First run only: downloading the PO-token provider (about 200 MB)...'
        if (-not (Test-Path (Join-Path $PotHome '.git'))) {
            & git clone --single-branch --branch 1.3.0 'https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git' $PotHome
            if ($LASTEXITCODE -ne 0) { throw 'provider download failed' }
        }
        Push-Location $PotServer
        try {
            & deno install --allow-scripts=npm:canvas --frozen
            if ($LASTEXITCODE -ne 0) { throw 'provider dependency install failed' }
        } finally {
            Pop-Location
        }
    }
    if (Test-Path (Join-Path $PotServer 'node_modules')) {
        $env:COLLECTOR_POT_SERVER_HOME = $PotServer
        Write-Host '  PO-token provider: ready (script mode)'
    } else {
        Write-Host '  PO-token provider: not ready; transcripts may stay blocked this run.'
    }
} catch {
    Write-Host "  PO-token provider setup failed ($($_.Exception.Message)); continuing without it - transcripts may stay blocked this run."
    $env:COLLECTOR_POT_SERVER_HOME = $null
}

# ------------------------------------------------------------------- ollama

if ($VisionOn) {
Say 'Checking the vision model (Ollama)'
function Test-Ollama {
    try {
        Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/version' -TimeoutSec 3 | Out-Null
        return $true
    } catch {
        return $false
    }
}
if (-not (Test-Ollama)) {
    Write-Host 'Starting Ollama...'
    Start-Process -FilePath 'ollama' -ArgumentList 'serve' -WindowStyle Hidden
    $waited = 0
    while (-not (Test-Ollama) -and $waited -lt 30) {
        Start-Sleep -Seconds 2
        $waited += 2
    }
    if (-not (Test-Ollama)) {
        Fail 'Ollama did not start. Open the Ollama app yourself, wait a few seconds, then run this again.'
    }
}
$Model = $env:COLLECTOR_VIDEO_MODEL
if (-not $Model) { $Model = $env:COLLECTOR_VISION_MODEL }
if (-not $Model) { $Model = 'qwen2.5vl:7b' }
$modelList = & ollama list 2>&1 | Out-String
if ($modelList -notmatch [regex]::Escape($Model)) {
    Write-Host "Downloading the vision model $Model (about 6 GB for the 7b, first run only)..."
    & ollama pull $Model
    $modelList = & ollama list 2>&1 | Out-String
    if ($modelList -notmatch [regex]::Escape($Model)) {
        Fail "Downloading the vision model $Model failed (see above). Check the internet connection and run this again."
    }
}
Write-Host "  model : $Model"
} else {
    $Model = $null
}

# ---------------------------------------------------------------------- run

Say 'Learning from gameplay and review video transcripts'
Write-Host 'This studies 2 breakout games + 1 popular benchmark, only using'
Write-Host 'videos that have captions. Light CPU/network only - no GPU.'
Write-Host 'It can take several minutes. Leave this window open.'
$env:COLLECTOR_VIDEO = '1'
if ($VisionOn) {
    $env:COLLECTOR_VIDEO_VISION = '1'
    $env:COLLECTOR_VIDEO_MODEL = $Model
} else {
    $env:COLLECTOR_VIDEO_VISION = $null
    $env:COLLECTOR_VIDEO_MODEL = $null
}
& $VenvPython (Join-Path $Repo 'video_learning.py')
$runCode = $LASTEXITCODE
if ($runCode -ne 0) {
    Write-Host "The learning run ended with an error (code $runCode). Any report"
    Write-Host 'changes below are still saved and pushed; the log has details.'
}

Say 'What this run learned'
$reportMd = Join-Path $Repo 'data\observations\reports\video-learning.md'
if (Test-Path $reportMd) {
    $inHealth = $false
    foreach ($line in (Get-Content $reportMd)) {
        if ($line -match '^## Last run health') { $inHealth = $true; continue }
        if ($inHealth -and $line -match '^## ') { break }
        if ($inHealth -and $line.Trim()) {
            Write-Host ($line -replace '\*\*', '')
        }
    }
} else {
    Write-Host 'No report file was produced. Check the log above.'
}

# --------------------------------------------------------------------- push

Say 'Saving the results to GitHub'
$changed = (Invoke-Git (@('status', '--porcelain', '--') + $ReportFiles)).Output
if (-not $changed.Trim()) {
    Write-Host 'The report did not change this run, so there is nothing to push.'
    Write-Host 'Done.'
    if ($script:TranscriptStarted) { Stop-Transcript | Out-Null }
    exit 0
}
& git add -- $ReportFiles
& git commit -m "Video learning (local): $(Get-Date -Format 'yyyy-MM-dd')"
if ($LASTEXITCODE -ne 0) {
    Fail 'Committing the results failed (see above). The results are still in this folder; run this again to retry.'
}
Write-Host 'Pushing. The first time, a browser window may open asking you to'
Write-Host 'sign in to GitHub - that is normal, complete it and this continues.'
$push = Invoke-Git @('push', 'origin', 'HEAD')
Write-Host $push.Output
if ($push.Code -ne 0) {
    Write-Host 'Push did not go through. Updating and trying once more...'
    $pull = Invoke-Git @('pull', '--rebase')
    Write-Host $pull.Output
    $push = Invoke-Git @('push', 'origin', 'HEAD')
    Write-Host $push.Output
}
if ($push.Code -ne 0) {
    Write-Host ''
    Write-Host 'The results are saved on this PC but could not be pushed to GitHub.'
    Write-Host 'If a sign-in window appeared and was closed or cancelled, run this'
    Write-Host 'again and complete the GitHub sign-in. Nothing is lost: the next'
    Write-Host 'run pushes these results together with its own.'
    if ($script:TranscriptStarted) { Stop-Transcript | Out-Null }
    exit 1
}
Write-Host 'Results pushed to GitHub. Done.'
if ($script:TranscriptStarted) { Stop-Transcript | Out-Null }
exit 0
