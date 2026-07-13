@echo off
setlocal
cd /d "%~dp0"

set "PYTHON=%CD%\venv\Scripts\python.exe"
if not exist "%PYTHON%" (
    echo Ambiente nao instalado. Execute install_desktop.bat primeiro.
    pause
    exit /b 1
)

"%PYTHON%" scripts\run_desktop.py
if errorlevel 1 pause
