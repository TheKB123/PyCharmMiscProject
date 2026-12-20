@echo off
net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

powershell -NoProfile -Command "Add-Type -AssemblyName PresentationFramework; $t = Get-ScheduledTask -TaskName 'BraveWorkspaceTiling'; if ($t.State -eq 'Disabled') { Enable-ScheduledTask -TaskName 'BraveWorkspaceTiling' | Out-Null } else { Disable-ScheduledTask -TaskName 'BraveWorkspaceTiling' | Out-Null }; $newState = (Get-ScheduledTask -TaskName 'BraveWorkspaceTiling').State; $label = if ($newState -eq 'Ready') { 'ON (Enabled)' } else { 'OFF (Disabled)' }; [System.Windows.MessageBox]::Show(\"Brave Startup Task is now: $label\", 'Startup Toggle', 'OK', 'Information') | Out-Null"

