@echo off
rem Emergency: bring back the normal taskbar + desktop if Storm ever leaves them hidden.
rem Works from the scripts folder or copied next to Storm.exe.
set "ROOT=%~dp0"
if not exist "%ROOT%Storm.exe" if not exist "%ROOT%storm.py" set "ROOT=%~dp0..\"
cd /d "%ROOT%"
if exist "%ROOT%Storm.exe" (
  start "" /wait "%ROOT%Storm.exe" --restore
) else (
  python storm.py --restore
)
echo.
echo Taskbar still missing? Type Y to restart Windows Explorer (safe; open folders will close).
choice /c YN /n /m "Restart Explorer? [Y/N] "
if errorlevel 2 exit /b 0
taskkill /f /im explorer.exe >nul
start explorer.exe
