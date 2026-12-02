@echo off
rem Run Storm from source (installs PySide6 the first time).
cd /d "%~dp0.."
where python >nul 2>nul || (echo Python 3.10+ is required: https://www.python.org/downloads/  ^(tick "Add python.exe to PATH"^) & pause & exit /b 1)
python -c "import PySide6" 2>nul || (echo Installing PySide6... & python -m pip install -r requirements.txt || (pause & exit /b 1))
start "" pythonw storm.py
