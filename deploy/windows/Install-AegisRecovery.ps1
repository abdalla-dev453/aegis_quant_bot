param(
    [Parameter(Mandatory = $true)][string]$Terminal64,
    [Parameter(Mandatory = $true)][string]$PythonExe,
    [Parameter(Mandatory = $true)][string]$TradingDirectory,
    [Parameter(Mandatory = $true)][string]$NssmExe,
    [string]$Mt5ConfigFile = "",
    [string]$TaskName = "Start MT5 - Aegis Quant",
    [string]$ServiceName = "AegisQuantBot"
)

$ErrorActionPreference = "Stop"
foreach ($path in @($Terminal64, $PythonExe, $TradingDirectory, $NssmExe)) {
    if (-not (Test-Path -LiteralPath $path)) { throw "Required path does not exist: $path" }
}
if ($Mt5ConfigFile -and -not (Test-Path -LiteralPath $Mt5ConfigFile)) {
    throw "MT5 configuration file does not exist: $Mt5ConfigFile"
}
$mainScript = Join-Path $TradingDirectory "main.py"
if (-not (Test-Path -LiteralPath $mainScript)) { throw "Bot entry point not found: $mainScript" }
$logs = Join-Path $TradingDirectory "logs"
New-Item -ItemType Directory -Force -Path $logs | Out-Null

# MT5 runs in the interactive trading user's session. Do not run this task as SYSTEM.
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME" -Delay "PT30S"
$terminalArgs = if ($Mt5ConfigFile) { "/config:`"$Mt5ConfigFile`"" } else { "" }
$action = New-ScheduledTaskAction -Execute $Terminal64 -Argument $terminalArgs -WorkingDirectory (Split-Path -Parent $Terminal64)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -User "$env:USERDOMAIN\$env:USERNAME" -RunLevel Highest -Force | Out-Null

# NSSM starts Python as a service and restarts process exits. Bot startup remains
# fail-closed until MT5/account/data recovery checks pass and an operator re-arms it.
& $NssmExe install $ServiceName $PythonExe $mainScript
if ($LASTEXITCODE -ne 0) { throw "NSSM service installation failed ($LASTEXITCODE)" }
& $NssmExe set $ServiceName AppDirectory $TradingDirectory
& $NssmExe set $ServiceName Start SERVICE_AUTO_START
& $NssmExe set $ServiceName AppExit Default Restart
& $NssmExe set $ServiceName AppRestartDelay 10000
& $NssmExe set $ServiceName AppStdout (Join-Path $logs "service_out.log")
& $NssmExe set $ServiceName AppStderr (Join-Path $logs "service_err.log")
& $NssmExe set $ServiceName AppStdoutCreationDisposition 4
& $NssmExe set $ServiceName AppStderrCreationDisposition 4
if ($LASTEXITCODE -ne 0) { throw "NSSM service configuration failed ($LASTEXITCODE)" }

# Use the same dedicated Windows identity as the interactive MT5 task, not
# LocalSystem. Invoke-CimMethod keeps the password out of process arguments.
$credential = Get-Credential -UserName "$env:USERDOMAIN\$env:USERNAME" -Message "Credentials for the dedicated Aegis trading Windows account"
$service = Get-CimInstance Win32_Service -Filter "Name='$ServiceName'"
$change = Invoke-CimMethod -InputObject $service -MethodName Change -Arguments @{
    StartName = $credential.UserName
    StartPassword = $credential.GetNetworkCredential().Password
}
if ($change.ReturnValue -ne 0) { throw "Could not assign the trading-user service identity (Win32_Service.Change=$($change.ReturnValue))" }

Write-Host "Configured scheduled MT5 start and automatic Python service restart."
Write-Host "The Python service uses the same Windows identity as the MT5 logon task."
Write-Host "Reboot/recovery drill still required; inspect Task Scheduler and Windows service status."
Write-Host "Start service with: & `"$NssmExe`" start $ServiceName"
