# Weekly outreach prep (Windows). Runs Claude Code headless (claude -p, Opus) with
# deploy/weekly-outreach-prompt.md: it audits the week's leads by hand in a browser
# and queues them for the owner. It never sends; the owner presses send in the app.
#
#   .\deploy\weekly-outreach-prep.ps1              run once now
#   .\deploy\weekly-outreach-prep.ps1 -Install     register the weekly Task Scheduler task
#   .\deploy\weekly-outreach-prep.ps1 -Uninstall   remove it
#
# Needs (see deploy/README.md): Claude Code logged in, Python 3 on PATH (python), a
# browser MCP for Claude Code (Playwright by default), and the user environment
# variables LEAD_AUDIT_API_URL and LEAD_AUDIT_API_KEY (the server's
# OUTREACH_PREP_API_KEY, never the main key). Optional: WEEKLY_PREP_MAX_LEADS
# (default 30), WEEKLY_PREP_MAX_TURNS (default 400), WEEKLY_PREP_BROWSER_MCP
# (default playwright).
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
$browser = $env:WEEKLY_PREP_BROWSER_MCP
if (-not $browser) { $browser = "playwright" }
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Error "python is not on PATH (the prep client deploy/outreach_prep_client.py needs Python 3)."
    exit 1
}
$py = "python"
$client = "$py deploy/outreach_prep_client.py"

Set-Location $Repo
$today = Get-Date -Format "yyyy-MM-dd"
$logDir = Join-Path $Repo "data\logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
New-Item -ItemType Directory -Force (Join-Path $Repo "data\weekly-prep\work") | Out-Null
$log = Join-Path $logDir "weekly-outreach-$today.log"

# A short single line prompt (no quotes, no newlines) survives claude.cmd and
# Windows PowerShell 5.1 native argument passing. The long instructions are in the
# prompt file, which the run reads itself.
$prompt = "Follow deploy/weekly-outreach-prompt.md exactly. Today is $today. WEEKLY_PREP_MAX_LEADS = $max. Client command: $client"

# Permissions are never skipped: only these tools can run. The only shell command is
# the locked down API client; nothing else can reach the app. Each entry is one argument.
$allowed = @(
    "Read(docs/**)", "Read(deploy/weekly-outreach-prompt.md)", "Read(data/weekly-prep/**)",
    "Write(data/weekly-prep/**)", "Edit(data/weekly-prep/**)",
    "mcp__$browser", "Bash(${client}:*)"
)

"$(Get-Date -Format s) weekly outreach prep start (max $max leads, max $turns turns)" | Tee-Object -FilePath $log -Append
# claude writes progress to stderr; do not let that stop the script.
$ErrorActionPreference = "Continue"
& claude -p $prompt --model opus --max-turns $turns --allowedTools $allowed 2>&1 |
    ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append
$code = $LASTEXITCODE
$ErrorActionPreference = "Stop"
"$(Get-Date -Format s) weekly outreach prep end (claude exit code $code). Summary: data\weekly-prep\$today.md" |
    Tee-Object -FilePath $log -Append
exit $code
