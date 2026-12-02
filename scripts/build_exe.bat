@echo off
rem Package Storm as a standalone Storm.exe (no Python needed to run it), the same way GitHub does.
cd /d "%~dp0.."
python -m pip install pyinstaller -r requirements.txt
python -m PyInstaller --noconfirm --noconsole --onefile --name Storm --icon assets\storm.ico storm.py
echo.
echo Done: dist\Storm.exe  (storm.json will be created next to it on first run)
pause
