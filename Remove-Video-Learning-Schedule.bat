@echo off
rem Removes the weekly automatic video-learning run. Manual runs with
rem Run-Video-Learning-Local.bat still work. Double-click to remove.
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\local_video_learning.ps1" -RemoveSchedule
echo.
echo Press any key to close this window.
pause >nul
