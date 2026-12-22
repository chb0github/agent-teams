# Runs the teams daemon or the SQS poller in the background and restarts it if it stops.
# install.ps1 creates the sign-in shortcuts that call this script.
param(
    [Parameter(Mandatory)][ValidateSet("daemon", "poller")][string]$Name,
    [Parameter(Mandatory)][string]$Python
)

# Only one copy per service and user.
$Created = $false
$Mutex = New-Object System.Threading.Mutex($true, "Local\agent-teams-$Name", [ref]$Created)
if (-not $Created) { exit 0 }

$LogDir = Join-Path $env:USERPROFILE ".cache\teams"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$Log = Join-Path $LogDir "$Name.log"
$env:PYTHONUTF8 = "1"

if ($Name -eq "daemon") {
    $Command = "`"$Python`" -u `"$(Join-Path $PSScriptRoot 'teams')`" daemon"
} else {
    $Command = "`"$Python`" -u `"$(Join-Path $PSScriptRoot 'teams-sqs-poller')`""
}

while ($true) {
    Start-Process -FilePath $env:ComSpec -ArgumentList "/d /s /c `"$Command >> `"$Log`" 2>&1`"" -NoNewWindow -Wait
    Start-Sleep -Seconds 10
}
