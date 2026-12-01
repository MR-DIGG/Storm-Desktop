@echo off
rem Rebuilds Storm.lnk (the pinnable Storm shortcut) on this PC, in case the bundled one doesn't work.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%~dp0Storm.lnk');" ^
  "$s.TargetPath=\"$env:WINDIR\System32\wscript.exe\";" ^
  "$s.Arguments='\"%~dp0Storm.vbs\"';" ^
  "$s.WorkingDirectory='%~dp0';" ^
  "$s.IconLocation='%~dp0assets\storm.ico,0';" ^
  "$s.Description='Storm - desktop shell';" ^
  "$s.Save()"
echo Made Storm.lnk. Right-click it ^> Show more options ^> Pin to taskbar (or drag it onto the taskbar).
pause
