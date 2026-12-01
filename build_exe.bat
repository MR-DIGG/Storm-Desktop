@echo off
rem Optional: package Storm as a standalone Storm.exe (no Python needed to run it).
cd /d "%~dp0"
python -m pip install pyinstaller -r requirements.txt
python -m PyInstaller --noconfirm --noconsole --onefile --name Storm storm.py
echo.
echo Done: dist\Storm.exe  (storm.json will be created next to it on first run)
pause
