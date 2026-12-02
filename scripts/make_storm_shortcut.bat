@echo off
rem Builds Storm.lnk (the pinnable Storm shortcut) in the Storm folder.
rem Uses Storm.exe if it's there, otherwise the silent Python launcher (scripts\Storm.vbs).
pushd "%~dp0.."
set "ROOT=%CD%\"
popd
if exist "%ROOT%Storm.exe" (
  powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%ROOT%Storm.lnk');" ^
    "$s.TargetPath='%ROOT%Storm.exe';" ^
    "$s.Arguments='';" ^
    "$s.WorkingDirectory='%ROOT%';" ^
    "$s.IconLocation='%ROOT%assets\storm.ico,0';" ^
    "$s.Description='Storm - desktop shell';" ^
    "$s.Save()"
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%ROOT%Storm.lnk');" ^
    "$s.TargetPath=\"$env:WINDIR\System32\wscript.exe\";" ^
    "$s.Arguments='\"%ROOT%scripts\Storm.vbs\"';" ^
    "$s.WorkingDirectory='%ROOT%';" ^
    "$s.IconLocation='%ROOT%assets\storm.ico,0';" ^
    "$s.Description='Storm - desktop shell';" ^
    "$s.Save()"
)
echo Made Storm.lnk in %ROOT%
echo Right-click it ^> Show more options ^> Pin to taskbar (or drag it onto the taskbar).
pause
