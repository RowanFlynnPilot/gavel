<#
.SYNOPSIS
    Fetch transcripts for stuck meetings from this machine, commit, and push.

.DESCRIPTION
    YouTube blocks GitHub Actions from captions and per-video metadata, so this
    machine's residential IP is the deployment's only transcript path. Run it
    from Task Scheduler several times a day.

    engine.fetch_transcripts --all pulls captions for agenda-only and
    never-ingested YouTube meetings, matches agenda-platform meetings to their
    channel recordings, and Whisper-transcribes audio-only jurisdictions
    (capped per run by MAX_AUDIO_JOBS). This script then commits everything
    new or changed under transcripts/ and pushes. No API key is needed here.

    It ends by starting the pipeline workflow (GitHub CLI, signed in as the
    operator), whether or not anything new was fetched: GitHub starts only
    some of the workflow's own scheduled runs, so this task is the schedule
    the tracker can count on. -NoPush starts nothing.

    A scheduled task has no console, so every run writes
    logs\refresh-<time>.log (kept 14 days), the only record of what it did.

.PARAMETER NoPush
    Fetch transcripts but don't commit or push. Useful for dry-runs.

.EXAMPLE
    .\scripts\refresh-transcripts.ps1

.EXAMPLE
    .\scripts\refresh-transcripts.ps1 -NoPush
#>

[CmdletBinding()]
param(
    [switch]$NoPush
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$LogDir = Join-Path $ProjectRoot "logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$LogFile = Join-Path $LogDir ("refresh-{0}.log" -f (Get-Date -Format "yyyy-MM-dd_HHmm"))
Get-ChildItem $LogDir -Filter "refresh-*.log" |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-14) } |
    Remove-Item -Force -Confirm:$false

function Write-Log([string]$Message) {
    $line = "{0} {1}" -f (Get-Date -Format "HH:mm:ss"), $Message
    Write-Host $line
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
}

# cmd.exe does the redirection so a native command's stderr never becomes a
# PowerShell ErrorRecord ($ErrorActionPreference = "Stop" would turn git's
# informational stderr into a crash). Returns the exit code.
function Invoke-Logged([string]$CommandLine) {
    Add-Content -Path $LogFile -Value "> $CommandLine" -Encoding UTF8
    cmd /c "$CommandLine >> `"$LogFile`" 2>&1"
    return $LASTEXITCODE
}

# GitHub starts only some of a workflow's scheduled runs (two or three of the
# six a day in late 2026, with gaps of up to 23 hours), so each run of this
# task starts the pipeline too. The workflow is the one that runs
# engine.pipeline, whatever the instance calls it. A run already queued or in
# progress is left alone: the workflow's concurrency group cancels the run in
# progress when a new one starts, which would throw away work it has paid for.
function Start-PipelineRun {
    $found = @(Get-ChildItem (Join-Path $ProjectRoot ".github\workflows") -Filter "*.yml" |
        Where-Object { Select-String -Path $_.FullName -Pattern "python -m engine.pipeline" -Quiet })
    if ($found.Count -ne 1) {
        Write-Log "[error] Expected one workflow that runs engine.pipeline, found $($found.Count); no run started"
        return 1
    }
    $workflow = $found[0].Name
    if (-not (Get-Command gh -ErrorAction SilentlyContinue)) {
        Write-Log "[error] GitHub CLI (gh) not found; no run of $workflow started"
        return 1
    }
    $json = gh run list --workflow $workflow --branch main --limit 10 --json status
    if ($LASTEXITCODE -ne 0) {
        Write-Log "[error] gh run list failed (exit $LASTEXITCODE); no run of $workflow started"
        return 1
    }
    $active = @(($json | ConvertFrom-Json) | Where-Object { $_.status -ne "completed" })
    if ($active.Count -gt 0) {
        Write-Log "[ci] A run of $workflow is already under way; not starting another"
        return 0
    }
    $code = Invoke-Logged "gh workflow run $workflow --ref main"
    if ($code -ne 0) {
        Write-Log "[error] gh workflow run $workflow failed (exit $code)"
        return 1
    }
    Write-Log "[ci] Started a run of $workflow"
    return 0
}

$env:PYTHONIOENCODING = "utf-8"
# Unbuffered, so the log is live and a run killed at the time limit still
# shows how far it got.
$env:PYTHONUNBUFFERED = "1"
$exitCode = 0
Write-Log "refresh-transcripts: $ProjectRoot"

$VenvScripts = Join-Path $ProjectRoot ".venv\Scripts"
$Python = Join-Path $VenvScripts "python.exe"
if (-not (Test-Path $Python)) {
    Write-Log "[error] Python venv not found at $Python"
    exit 2
}
# The engine's channel listing runs a bare "yt-dlp", and the venv is not
# activated here: put the venv's copy (the one the weekly update below keeps
# current) first on PATH.
$env:Path = "$VenvScripts;$env:Path"

# Weekly: keep the YouTube-facing libraries current. yt-dlp has to track
# YouTube's changes; a copy a few months old stops extracting.
$Stamp = Join-Path $LogDir ".deps-updated"
if (-not (Test-Path $Stamp) -or ((Get-Date) - (Get-Item $Stamp).LastWriteTime).TotalDays -ge 7) {
    Write-Log "[pip] Weekly update of yt-dlp and youtube-transcript-api"
    $code = Invoke-Logged "`"$Python`" -m pip install --upgrade --quiet yt-dlp youtube-transcript-api"
    if ($code -eq 0) {
        Set-Content -Path $Stamp -Value (Get-Date -Format o)
    } else {
        Write-Log "[warn] pip upgrade failed (exit $code); continuing with installed versions"
    }
}

Write-Log "[git] Pulling latest from origin/main"
$code = Invoke-Logged "git pull --rebase --autostash origin main"
if ($code -ne 0) {
    Write-Log "[warn] git pull failed (exit $code); proceeding with the local copy"
}

Write-Log "[fetch] python -m engine.fetch_transcripts --all"
$fetchExit = Invoke-Logged "`"$Python`" -m engine.fetch_transcripts --all"
if ($fetchExit -ne 0) {
    Write-Log "[error] engine.fetch_transcripts exited $fetchExit (details above)"
    $exitCode = 1
}

# Boards whose sites refuse cloud servers (agendas.fetch_from "residential"
# in instance.json) are read from this connection too: their agendas and
# minutes go to portal_cache/ for CI to summarize. A no-op when no board is
# set that way.
Write-Log "[fetch] python -m engine.fetch_portals"
$portalExit = Invoke-Logged "`"$Python`" -m engine.fetch_portals"
if ($portalExit -ne 0) {
    Write-Log "[error] engine.fetch_portals exited $portalExit (details above)"
    $exitCode = 1
}

# Commit everything new or changed under transcripts/ and portal_cache/, not
# just what this run created: a run killed at the time limit leaves finished
# transcripts on disk that a before/after comparison would never push.
Invoke-Logged "git add transcripts/" | Out-Null
if (Test-Path (Join-Path $ProjectRoot "portal_cache")) {
    Invoke-Logged "git add portal_cache/" | Out-Null
}
# Agendas and minutes a person saved for a board the tracker cannot read
# (agendas.adapter "intake"): whatever is in intake/ goes up with the rest.
if (Test-Path (Join-Path $ProjectRoot "intake")) {
    Invoke-Logged "git add intake/" | Out-Null
}
$staged = @(git diff --cached --name-only -- transcripts/ portal_cache/ intake/)
if ($staged.Count -eq 0) {
    Write-Log "[done] Nothing new under transcripts/, portal_cache/ or intake/."
    if (-not $NoPush -and (Start-PipelineRun) -ne 0) { $exitCode = 1 }
    exit $exitCode
}
$txt = @($staged | Where-Object { $_ -like "transcripts/*.txt" })
$portal = @($staged | Where-Object { $_ -like "portal_cache/*" })
$intake = @($staged | Where-Object { $_ -like "intake/*" })
Write-Log "[ok] $($staged.Count) changed file(s): $($txt.Count) transcript(s), $($portal.Count) portal file(s), $($intake.Count) saved document(s)"
$staged | ForEach-Object { Write-Log "       $_" }

if ($NoPush) {
    Write-Log "[skip] -NoPush set; changes left staged."
    exit $exitCode
}

$MsgFile = Join-Path $LogDir ".commit-msg"
if ($txt.Count -gt 0) {
    $names = ($txt | ForEach-Object { Split-Path $_ -Leaf }) -join "`n"
    $msg = "chore: fetch transcripts for $($txt.Count) stuck meeting(s) [skip ci]`n`n$names"
} elseif ($intake.Count -gt 0) {
    $msg = "chore: add $($intake.Count) saved agenda or minutes file(s) [skip ci]"
} elseif ($portal.Count -eq $staged.Count) {
    $msg = "chore: update portal documents [skip ci]"
} else {
    $msg = "chore: update transcript metadata [skip ci]"
}
Set-Content -Path $MsgFile -Value $msg -Encoding ASCII

$code = Invoke-Logged "git commit -F `"$MsgFile`""
if ($code -ne 0) {
    Write-Log "[error] git commit failed (exit $code)"
    exit 1
}

$code = Invoke-Logged "git push origin main"
if ($code -ne 0) {
    Write-Log "[warn] Push rejected; rebasing on origin/main and retrying"
    Invoke-Logged "git pull --rebase --autostash origin main" | Out-Null
    $code = Invoke-Logged "git push origin main"
}
if ($code -ne 0) {
    Write-Log "[error] git push failed (exit $code)"
    exit 1
}

Write-Log "[done] Pushed."
if ((Start-PipelineRun) -ne 0) { $exitCode = 1 }
exit $exitCode
