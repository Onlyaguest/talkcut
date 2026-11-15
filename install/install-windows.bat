@echo off
chcp 65001 >nul
echo Installing... please wait (10-30 min).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-windows.ps1" %*
echo.
pause
