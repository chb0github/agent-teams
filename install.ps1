$ErrorActionPreference = "Stop"

$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$BinDir = Join-Path $env:USERPROFILE ".local\bin"
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null

$CmdPath = Join-Path $BinDir "teams.cmd"
$ScriptPath = Join-Path $RepoDir "bin\teams"
Set-Content -Path $CmdPath -Value "@echo off`r`npython `"$ScriptPath`" %*"
Write-Host "✓ Created $CmdPath"

$PollerCmdPath = Join-Path $BinDir "teams-sqs-poller.cmd"
$PollerPath = Join-Path $RepoDir "bin\teams-sqs-poller"
Set-Content -Path $PollerCmdPath -Value "@echo off`r`npython `"$PollerPath`" %*"
Write-Host "✓ Created $PollerCmdPath"

$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($UserPath -notlike "*$BinDir*") {
    [Environment]::SetEnvironmentVariable("Path", "$UserPath;$BinDir", "User")
    Write-Host "✓ Added $BinDir to User PATH (restart terminal to take effect)"
}

foreach ($SkillParent in @(
    (Join-Path $env:USERPROFILE ".gemini\antigravity-cli\skills"),
    (Join-Path $env:USERPROFILE ".claude\skills"),
    (Join-Path $env:USERPROFILE ".codex\skills")
)) {
    if (Test-Path $SkillParent) {
        $Target = Join-Path $SkillParent "teams"
        if (Test-Path $Target) { Remove-Item -Recurse -Force $Target }
        New-Item -ItemType Junction -Path $Target -Target $RepoDir | Out-Null
        Write-Host "✓ Linked $Target -> $RepoDir"
    }
}

# Start the daemon now and at every sign-in. The poller is added once the AWS relay is configured.
$Services = @("daemon")
$ConfigPath = Join-Path $env:USERPROFILE ".config\teams\config.json"
if (Test-Path (Join-Path $env:USERPROFILE ".config\teams\device.json")) {
    $Services = @()
    Write-Host "- This computer is connected with 'teams login', so no background programs are needed."
} elseif ((Test-Path $ConfigPath) -and (Get-Content $ConfigPath -Raw | ConvertFrom-Json).sqs_queue_url) {
    if (Get-Command aws -ErrorAction SilentlyContinue) {
        $Services += "poller"
    } else {
        Write-Host "! sqs_queue_url is set but the AWS CLI was not found. Install it and run install.ps1 again to start the poller."
    }
} else {
    Write-Host "- Poller not started: no sqs_queue_url in $ConfigPath. To use the AWS relay, add it and run install.ps1 again."
}

$PythonExe = (Get-Command python).Source
$PowerShellExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
$ServiceScript = Join-Path $RepoDir "bin\teams-service.ps1"
$StartupDir = [Environment]::GetFolderPath("Startup")
$Shell = New-Object -ComObject WScript.Shell

foreach ($Service in $Services) {
    $ServiceArgs = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$ServiceScript`" -Name $Service -Python `"$PythonExe`""

    # Stop the copy started by an earlier install, so the new code is used.
    Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains($ServiceScript) -and $_.CommandLine.Contains("-Name $Service ") } |
        ForEach-Object { & taskkill.exe /PID $_.ProcessId /T /F | Out-Null }

    $LinkPath = Join-Path $StartupDir "agent-teams $Service.lnk"
    $Link = $Shell.CreateShortcut($LinkPath)
    $Link.TargetPath = $PowerShellExe
    $Link.Arguments = $ServiceArgs
    $Link.WindowStyle = 7
    $Link.Save()
    Start-Process -FilePath $PowerShellExe -ArgumentList $ServiceArgs -WindowStyle Hidden
    Write-Host "✓ Started $Service and added it to sign-in: $LinkPath"
}
