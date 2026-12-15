@echo off
rem Sets up the weekly automatic run: every Monday 9:00 AM when this
rem PC is on, catching up later if it was off. Double-click once.
rem Running it again just replaces the schedule with the same one.
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\local_video_learning.ps1" -InstallSchedule
echo.
echo Press any key to close this window.
pause >nul
