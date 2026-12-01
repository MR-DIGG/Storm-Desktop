@echo off
rem Emergency: bring back the normal taskbar + desktop if Storm ever leaves them hidden.
cd /d "%~dp0"
if exist "%~dp0Storm.exe" (
  start "" /wait "%~dp0Storm.exe" --restore
) else (
  python storm.py --restore
)
echo.
echo Taskbar still missing? Type Y to restart Windows Explorer (safe; open folders will close).
choice /c YN /n /m "Restart Explorer? [Y/N] "
if errorlevel 2 exit /b 0
taskkill /f /im explorer.exe >nul
start explorer.exe
