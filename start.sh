#!/bin/bash
# Script para iniciar o NF-e Downloader no Linux/macOS

echo "========================================"
echo " NF-e Downloader - Startup Script"
echo "========================================"
echo ""

PYTHON_BIN="venv/bin/python"

# Verifica se venv existe
if [ ! -f "$PYTHON_BIN" ]; then
    echo "[*] Criando virtual environment..."
    python3 -m venv venv
fi

# Instala dependencias
echo "[*] Verificando dependências..."
"$PYTHON_BIN" -m pip install -q -r requirements.txt

# Verifica .env
if [ ! -f ".env" ]; then
    echo ""
    echo "[!] Arquivo .env não encontrado!"
    echo "[*] Copiando .env.example para .env..."
    cp .env.example .env
    echo "[*] Arquivo .env criado com defaults de modo mock local."
fi

# Inicializa banco
echo "[*] Inicializando banco de dados..."
"$PYTHON_BIN" -c "from app.database import init_db; init_db(); print('[OK] Banco de dados inicializado')" 2>/dev/null

APP_URL=$("$PYTHON_BIN" -c "from app.config import settings; print(f'http://{settings.app_host}:{settings.app_port}')")

# Inicia aplicacao
echo ""
echo "========================================"
echo "[*] Iniciando aplicação..."
echo "[*] Acesse em: $APP_URL"
echo "[*] Pressione CTRL+C para parar"
echo "========================================"
echo ""

"$PYTHON_BIN" app/main.py
