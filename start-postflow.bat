@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-postflow.ps1"
if errorlevel 1 (
    echo.
    echo Press any key to close this window.
    pause >nul
)
