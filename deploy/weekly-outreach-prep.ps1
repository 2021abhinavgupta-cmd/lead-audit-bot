# Weekly outreach prep (Windows). Runs Claude Code headless (claude -p, Sonnet by default) with
# deploy/weekly-outreach-prompt.md: it audits the week's leads by hand in a browser
# and queues them for the owner. It never sends; the owner presses send in the app.
#
#   .\deploy\weekly-outreach-prep.ps1              run once now
#   .\deploy\weekly-outreach-prep.ps1 -Install     register the weekly Task Scheduler task
#   .\deploy\weekly-outreach-prep.ps1 -Uninstall   remove it
#
# Needs (see deploy/README.md): Claude Code logged in, Python 3 on PATH (python),
# npx (Node.js) for the Playwright MCP, and the user environment variables
# LEAD_AUDIT_API_URL and LEAD_AUDIT_API_KEY (the server's OUTREACH_PREP_API_KEY,
# never the main key). Optional: WEEKLY_PREP_MAX_LEADS (default 30),
# WEEKLY_PREP_MAX_TURNS (default 400), PREP_CLAUDE_MODEL (default sonnet), WEEKLY_PREP_BROWSER_MCP (the MCP server
# name, default playwright), WEEKLY_PREP_BLOCKED_ORIGINS (more app origins for
# the browser to block, e.g. the public Tailscale Funnel URL).
#
# Guards around the run (deploy/README.md "Isolation"):
# - The prep lock (server side, the real guard): before claude starts this script
#   turns it on with the prep key (deploy/prep_launcher.py lock on) and turns it
#   off after claude exits, also on failure. While it is on the app refuses, for
#   any key, every route that sends or changes sending, cap or delivery state, so
#   a browser that loads the app (its bundle carries the main key) still cannot
#   send. It expires on its own (OUTREACH_PREP_LOCK_HOURS, default 10). If the
#   lock cannot be turned on, the run does not start.
# - Clearing the lock early needs the one time token "lock on" printed; this script
#   keeps it in a variable (not the environment claude inherits, not the log, not
#   disk), so a run that read the prep key still cannot unlock.
# - --disallowedTools denies Grep, Glob and reads of .env files and the database.
# - claude runs with --strict-mcp-config and a generated MCP config that lists
#   only the Playwright MCP, with the app's own origins blocked. That is a soft
#   layer (not a security boundary, redirects are not covered). For the strongest
#   isolation run this job under a dedicated OS user.
param(
    [switch]$Install,
    [switch]$Uninstall,
    [string]$Day = "Monday",
    [string]$At = "07:00"
)

$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $PSScriptRoot
$TaskName = "LeadAuditWeeklyOutreachPrep"
$Script = Join-Path $PSScriptRoot "weekly-outreach-prep.ps1"

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output "Removed the scheduled task $TaskName."
    exit 0
}

if ($Install) {
    $action  = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$Script`""
    $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $Day -At $At
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 8)
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force `
        -Description "Weekly headless Claude Code outreach prep (audits and queues, never sends)" | Out-Null
    Write-Output "Registered ${TaskName}: every $Day at $At (local time), as the current user, only while that user is logged on."
    exit 0
}

# --- run once now ---------------------------------------------------------------
if (-not (Get-Command claude -ErrorAction SilentlyContinue)) {
    Write-Error "claude is not on PATH. Install Claude Code and log in with 'claude login'."
    exit 1
}
foreach ($name in "LEAD_AUDIT_API_URL", "LEAD_AUDIT_API_KEY") {
    if (-not [Environment]::GetEnvironmentVariable($name)) {
        Write-Error "$name is not set. Set it as a user environment variable (see deploy/README.md)."
        exit 1
    }
}
$max = $env:WEEKLY_PREP_MAX_LEADS
if (-not $max) { $max = "30" }
if ($max -notmatch '^\d+$') {
    Write-Error "WEEKLY_PREP_MAX_LEADS must be a whole number, got '$max'."
    exit 1
}
$turns = $env:WEEKLY_PREP_MAX_TURNS
if (-not $turns) { $turns = "400" }
if ($turns -notmatch '^\d+$') {
    Write-Error "WEEKLY_PREP_MAX_TURNS must be a whole number, got '$turns'."
    exit 1
}
$model = $env:PREP_CLAUDE_MODEL
if (-not $model) { $model = "claude-sonnet-5-5" }
if ($model -notmatch '^[A-Za-z0-9._\[\]-]{1,60}$') {
    Write-Error "PREP_CLAUDE_MODEL must be a model alias or name such as sonnet, got '$model'."
    exit 1
}
$browser = $env:WEEKLY_PREP_BROWSER_MCP
if (-not $browser) { $browser = "playwright" }
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Error "python is not on PATH (the prep client deploy/outreach_prep_client.py needs Python 3)."
    exit 1
}
$py = "python"
$client = "$py deploy/outreach_prep_client.py"
# Draws the red marks on a screenshot before upload (Pillow, no network, data/ only).
$annotate = "$py deploy/annotate_shot.py"
# Launcher only: the Claude run is never allowed to run this file.
$launcher = "deploy/prep_launcher.py"

Set-Location $Repo
$today = Get-Date -Format "yyyy-MM-dd"
$logDir = Join-Path $Repo "data\logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
New-Item -ItemType Directory -Force (Join-Path $Repo "data\weekly-prep\work") | Out-Null
$log = Join-Path $logDir "weekly-outreach-$today.log"
$mcpConfig = Join-Path $Repo "data\weekly-prep\work\mcp-config.json"

# A short single line prompt (no quotes, no newlines) survives claude.cmd and
# Windows PowerShell 5.1 native argument passing. The long instructions are in the
# prompt file, which the run reads itself.
$prompt = "Follow deploy/weekly-outreach-prompt.md exactly. Today is $today. WEEKLY_PREP_MAX_LEADS = $max. Client command: $client. Annotate command: $annotate"

# Permissions are never skipped: only these tools can run. The only shell commands are
# the locked down API client and the screenshot marker (no network, reads and writes
# images inside data/ only); the browser can still load pages (see the guards at the
# top: the prep lock is what stops it sending). Each entry is one argument.
$allowed = @(
    "Read(docs/**)", "Read(deploy/weekly-outreach-prompt.md)", "Read(data/weekly-prep/**)",
    "Write(data/weekly-prep/**)", "Edit(data/weekly-prep/**)",
    "mcp__$browser", "Bash(${client}:*)", "Bash(${annotate}:*)"
)
# Deny rules (they win over every allow, including the default no-approval reads
# inside the working directory): no Grep or Glob at all, no reading of .env files
# or the database by the file tools or by the read-only shell commands Claude Code
# would otherwise run unprompted, and no PowerShell tool. Paths are gitignore-style
# Read rules as Claude Code documents them. A dedicated OS user that cannot read the
# repo .env is still the strongest guard (deploy/README.md).
$denied = @(
    "Grep", "Glob", "PowerShell",
    "Read(./.env)", "Read(./.env.*)", "Read(**/.env)", "Read(**/.env.*)",
    "Read(./data/*.db*)", "Read(./data/*.sqlite*)",
    "Write(data/weekly-prep/live/**)", "Edit(data/weekly-prep/live/**)",
    "Bash(cat *)", "Bash(head *)", "Bash(tail *)", "Bash(grep *)", "Bash(find *)",
    "Bash(diff *)", "Bash(sed *)", "Bash(git *)", "Bash(echo *)"
)

"$(Get-Date -Format s) weekly outreach prep start (max $max leads, max $turns turns)" | Tee-Object -FilePath $log -Append
$ErrorActionPreference = "Continue"

# Only the Playwright MCP, the app's own origins blocked, output in data\weekly-prep\work.
& $py $launcher mcp-config --out $mcpConfig --name $browser 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append
if ($LASTEXITCODE -ne 0) {
    "$(Get-Date -Format s) could not write the MCP config; the run did not start." | Tee-Object -FilePath $log -Append
    exit 1
}

# The prep lock: on before claude starts; if the app refuses it, nothing runs. The
# one time token that clears it early stays in this script variable only: never in
# $env: (claude inherits the environment), never in the log, never on disk.
$lockToken = ""
$lockOut = @(& $py $launcher lock on 2>&1 | ForEach-Object { "$_" })
$lockRc = $LASTEXITCODE
$lockOut | Where-Object { $_ -notlike "PREP_LOCK_TOKEN=*" } | Tee-Object -FilePath $log -Append
foreach ($line in $lockOut) {
    if ($line -like "PREP_LOCK_TOKEN=*") { $lockToken = $line.Substring("PREP_LOCK_TOKEN=".Length) }
}
$lockOut = $null
if ($lockRc -ne 0 -or -not $lockToken) {
    "$(Get-Date -Format s) the app did not turn the prep lock on; the run did not start." | Tee-Object -FilePath $log -Append
    exit 1
}

$code = 1
try {
    # claude writes progress to stderr; that must not stop the script.
    & claude -p $prompt --model $model --effort medium --max-turns $turns --strict-mcp-config --mcp-config $mcpConfig --setting-sources local --disable-slash-commands `
        --allowedTools $allowed --disallowedTools $denied 2>&1 |
        ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append
    $code = $LASTEXITCODE
}
finally {
    # Always, also when claude failed or the script was stopped.
    & $py $launcher lock off "--token=$lockToken" 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append
    if ($LASTEXITCODE -ne 0) {
        "$(Get-Date -Format s) could not turn the prep lock off; it expires on its own." | Tee-Object -FilePath $log -Append
    }
}
$ErrorActionPreference = "Stop"
"$(Get-Date -Format s) weekly outreach prep end (claude exit code $code). Summary: data\weekly-prep\$today.md" |
    Tee-Object -FilePath $log -Append
exit $code
