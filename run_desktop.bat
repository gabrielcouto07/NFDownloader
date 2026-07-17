@echo off
setlocal
cd /d "%~dp0"

if exist "%CD%\dist\FiscalDownloader\FiscalDownloader.exe" (
    start "" "%CD%\dist\FiscalDownloader\FiscalDownloader.exe"
    exit /b 0
)

set "PYTHON=%CD%\venv\Scripts\python.exe"
if not exist "%PYTHON%" (
    echo Ambiente nao instalado. Execute install_desktop.bat primeiro.
    pause
    exit /b 1
)

call "%CD%\venv\Scripts\activate.bat"
if errorlevel 1 (
    echo Falha ao ativar o ambiente virtual.
    pause
    exit /b 1
)

"%PYTHON%" scripts\run_desktop.py
if errorlevel 1 pause
