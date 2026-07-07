@echo off
setlocal EnableExtensions EnableDelayedExpansion

cd /d "%~dp0"

echo ========================================
echo  NFS-e Downloader - Startup Script
echo ========================================
echo.

set "PROJECT_DIR=%CD%"
set "VENV_DIR=%PROJECT_DIR%\venv"
set "VENV_PYTHON=%VENV_DIR%\Scripts\python.exe"
set "VENV_PIP=%VENV_DIR%\Scripts\pip.exe"
set "VENV_ACTIVATE=%VENV_DIR%\Scripts\activate.bat"
set "STARTUP_ENV_FILE=%TEMP%\nfse_downloader_startup_env.tmp"
set "BOOTSTRAP_PYTHON="
set "APP_HOST=127.0.0.1"
set "APP_PORT=8001"
set "APP_URL=http://127.0.0.1:8001"

if not exist "%VENV_PYTHON%" (
    echo [*] Ambiente virtual local nao encontrado em "%VENV_DIR%".
    echo [*] Criando venv local do projeto...

    where py >nul 2>&1
    if not errorlevel 1 (
        set "BOOTSTRAP_PYTHON=py -3.13"
        %BOOTSTRAP_PYTHON% -m venv venv >nul 2>&1
        if errorlevel 1 (
            set "BOOTSTRAP_PYTHON=py -3"
            %BOOTSTRAP_PYTHON% -m venv venv >nul 2>&1
        )
    )

    if not exist "%VENV_PYTHON%" (
        where python >nul 2>&1
        if errorlevel 1 (
            echo [!] Nenhum interpretador Python foi encontrado para criar o venv.
            echo [!] Instale Python 3 e execute novamente este script.
            pause
            exit /b 1
        )
        set "BOOTSTRAP_PYTHON=python"
        python -m venv venv
        if errorlevel 1 (
            echo [!] Falha ao criar o ambiente virtual local.
            pause
            exit /b 1
        )
    )
)

if not exist "%VENV_PYTHON%" (
    echo [!] O ambiente virtual nao foi criado corretamente.
    pause
    exit /b 1
)

call "%VENV_ACTIVATE%"
if errorlevel 1 (
    echo [!] Falha ao ativar o ambiente virtual.
    pause
    exit /b 1
)

echo [*] Python do venv selecionado:
echo     %VENV_PYTHON%
echo.

echo [*] Diagnostico do ambiente
"%VENV_PYTHON%" --version
where python
"%VENV_PIP%" --version
echo.

echo [*] Instalando/atualizando dependencias do projeto...
"%VENV_PYTHON%" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
    echo [!] Falha ao instalar as dependencias de requirements.txt.
    pause
    exit /b 1
)

echo.
echo [*] Confirmando pacote cryptography no venv...
"%VENV_PIP%" show cryptography
if errorlevel 1 (
    echo [!] O pacote cryptography nao foi encontrado no venv apos a instalacao.
    echo [!] Rode manualmente: venv\Scripts\python.exe -m pip install -r requirements.txt
    pause
    exit /b 1
)

if not exist ".env" (
    echo.
    echo [*] Arquivo .env nao encontrado. Copiando .env.example...
    copy .env.example .env >nul
)

echo.
echo [*] Inicializando banco de dados...
"%VENV_PYTHON%" -c "from app.database import init_db; init_db(); print('[OK] Banco de dados inicializado')"
if errorlevel 1 (
    echo [!] Falha ao inicializar o banco de dados.
    pause
    exit /b 1
)

del "%STARTUP_ENV_FILE%" >nul 2>&1
"%VENV_PYTHON%" -c "from app.config import settings; print(f'APP_HOST={settings.app_host}'); print(f'APP_PORT={settings.app_port}'); print(f'APP_URL=http://{settings.app_host}:{settings.app_port}'); print(f'RUNTIME_MODE={settings.runtime_mode()}'); print(f'SEFAZ_ENV_LABEL={settings.sefaz_env_label()}')" > "%STARTUP_ENV_FILE%"
for /f "usebackq tokens=1,* delims==" %%A in ("%STARTUP_ENV_FILE%") do (
    set "%%A=%%B"
)
del "%STARTUP_ENV_FILE%" >nul 2>&1

echo.
echo [*] Conferindo porta %APP_PORT%...
set "PORT_IN_USE="
for /f "usebackq delims=" %%I in (`powershell -NoProfile -Command "$conn = Get-NetTCPConnection -LocalPort %APP_PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; if ($conn) { $conn.OwningProcess }"`) do (
    set "PORT_IN_USE=%%I"
)

if defined PORT_IN_USE (
    echo [!] A porta %APP_PORT% ja esta em uso. O app nao sera iniciado duas vezes.
    powershell -NoProfile -Command "$proc = Get-CimInstance Win32_Process -Filter 'ProcessId = %PORT_IN_USE%'; if ($proc) { Write-Host ('    Processo: ' + $proc.Name + ' (PID ' + $proc.ProcessId + ')'); Write-Host ('    Comando : ' + $proc.CommandLine) } else { Write-Host '    Nao foi possivel identificar o processo.' }"
    echo [!] Encerre o processo acima ou altere APP_PORT no .env antes de tentar novamente.
    pause
    exit /b 1
)

echo.
echo ========================================
echo [*] Iniciando aplicacao com o Python do venv
echo [*] URL: %APP_URL%
echo [*] Modo: %RUNTIME_MODE%
echo [*] Ambiente: %SEFAZ_ENV_LABEL%
echo [*] Python: %VENV_PYTHON%
echo [*] Pressione CTRL+C para parar
echo ========================================
echo.

"%VENV_PYTHON%" -m uvicorn app.main:app --host "%APP_HOST%" --port %APP_PORT%

pause
