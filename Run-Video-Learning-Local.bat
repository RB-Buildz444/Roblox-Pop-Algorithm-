@echo off
rem Collector video learning on this PC (YouTube blocks GitHub's
rem servers, so the weekly run lives here). Double-click to run now.
rem First run may install missing tools, download the vision model,
rem and open a browser window to sign in to GitHub - all normal.
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\local_video_learning.ps1"
echo.
echo Finished. Press any key to close this window.
pause >nul
