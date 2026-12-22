$ErrorActionPreference = "Stop"

$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$BinDir = Join-Path $env:USERPROFILE ".local\bin"
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null

$CmdPath = Join-Path $BinDir "teams.cmd"
$ScriptPath = Join-Path $RepoDir "bin\teams"
Set-Content -Path $CmdPath -Value "@echo off`r`npython `"$ScriptPath`" %*"
Write-Host "✓ Created $CmdPath"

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
