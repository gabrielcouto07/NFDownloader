@echo off
setlocal
cd /d "%~dp0"

if not exist "venv\Scripts\python.exe" (
    py -3 -m venv venv
    if errorlevel 1 exit /b 1
)

set "PYTHON=%CD%\venv\Scripts\python.exe"
"%PYTHON%" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 exit /b 1

"%PYTHON%" -m playwright install chromium
if errorlevel 1 exit /b 1

"%PYTHON%" -m pip check
if errorlevel 1 exit /b 1

echo Instalacao concluida. Use run_desktop.bat para iniciar.
pause
