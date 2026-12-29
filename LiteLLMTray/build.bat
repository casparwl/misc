@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [1/2] Generating icon...
call .venv\Scripts\python.exe make_icon.py
if errorlevel 1 goto :fail

echo [2/2] Building executable...
call .venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed --name LiteLLMTray --icon icon.ico --add-data "icon.ico;." app.py
if errorlevel 1 goto :fail

echo.
echo Build OK: %~dp0dist\LiteLLMTray.exe
exit /b 0

:fail
echo BUILD FAILED
exit /b 1
