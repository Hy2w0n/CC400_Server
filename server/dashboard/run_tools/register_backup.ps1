$ErrorActionPreference = 'Stop'
$projectDir = Split-Path -Parent $PSScriptRoot
$taskName = 'ColdChain-DB-Backup-10min'
$python = Join-Path $projectDir 'venv\Scripts\pythonw.exe'
$script = Join-Path $projectDir 'db_backup.py'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Create project/venv first.' }
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    throw 'This task already exists. Check it in Task Scheduler before registering.'
}
$profileDir = Join-Path $env:LOCALAPPDATA 'ColdChain\aws-ingest-20261122'
foreach ($profile in @('backup.dpapi', 'local.dpapi')) {
    if (-not (Test-Path -LiteralPath (Join-Path $profileDir $profile) -PathType Leaf)) {
        throw 'Run setup_profiles.py first from this Windows account.'
    }
}
if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'aws\ssh_config') -PathType Leaf)) {
    throw 'Create and verify run_tools/aws/ssh_config first.'
}
$action = New-ScheduledTaskAction -Execute $python -Argument ('-B "' + $script + '" backup --verify') -WorkingDirectory $projectDir
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 10)
$principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().User.Value) -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 45)
$task = New-ScheduledTask -Action $action -Trigger $trigger -Principal $principal -Settings $settings
Register-ScheduledTask -TaskName $taskName -InputObject $task | Out-Null
Write-Output 'ColdChain-DB-Backup-10min registered for the current signed-in user.'
