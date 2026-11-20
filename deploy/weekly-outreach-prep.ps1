# Weekly outreach prep (Windows). Runs Claude Code headless (claude -p, Opus) with
# deploy/weekly-outreach-prompt.md: it audits the week's leads by hand in a browser
# and queues them for the owner. It never sends; the owner presses send in the app.
#
#   .\deploy\weekly-outreach-prep.ps1              run once now
#   .\deploy\weekly-outreach-prep.ps1 -Install     register the weekly Task Scheduler task
#   .\deploy\weekly-outreach-prep.ps1 -Uninstall   remove it
#
# Needs (see deploy/README.md): Claude Code logged in, a browser MCP for Claude Code
# (Playwright by default), and the user environment variables LEAD_AUDIT_API_URL and
# LEAD_AUDIT_API_KEY. Optional: WEEKLY_PREP_MAX_LEADS (default 30),
# WEEKLY_PREP_BROWSER_MCP (default playwright).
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
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
        -Description "Weekly headless Claude Code outreach prep (audits and queues, never sends)" | Out-Null
    Write-Output "Registered ${TaskName}: every $Day at $At (local time), as the current user."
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
$browser = $env:WEEKLY_PREP_BROWSER_MCP
if (-not $browser) { $browser = "playwright" }

Set-Location $Repo
$today = Get-Date -Format "yyyy-MM-dd"
$logDir = Join-Path $Repo "data\logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
New-Item -ItemType Directory -Force (Join-Path $Repo "data\weekly-prep") | Out-Null
$log = Join-Path $logDir "weekly-outreach-$today.log"

$prompt = (Get-Content (Join-Path $PSScriptRoot "weekly-outreach-prompt.md") -Raw) +
    "`n`n## Run parameters`n`nToday is $today. WEEKLY_PREP_MAX_LEADS = $max.`n"

# Permissions are never skipped: only these tools can run. Bash is limited to
# curl (app API) plus printf and base64 (to build the screenshot upload body).
$allowed = "Read,Write(data/weekly-prep/**),mcp__$browser,Bash(curl:*),Bash(printf:*),Bash(base64:*)"

"$(Get-Date -Format s) weekly outreach prep start (max $max leads)" | Tee-Object -FilePath $log -Append
& claude -p $prompt --model opus --allowedTools $allowed 2>&1 |
    ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append
$code = $LASTEXITCODE
"$(Get-Date -Format s) weekly outreach prep end (exit $code). Summary: data\weekly-prep\$today.md" |
    Tee-Object -FilePath $log -Append
exit $code
