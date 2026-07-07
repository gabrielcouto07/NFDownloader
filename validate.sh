#!/bin/bash
# Script de validação rápida — NF-e Downloader

echo "🔍 Validando NF-e Downloader v1.0.0..."
echo ""

# Cores
GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

PASSED=0
FAILED=0

# Função para testar arquivo
check_file() {
    if [ -f "$1" ]; then
        echo -e "${GREEN}✓${NC} $1"
        ((PASSED++))
    else
        echo -e "${RED}✗${NC} FALTA: $1"
        ((FAILED++))
    fi
}

# Função para testar diretório
check_dir() {
    if [ -d "$1" ]; then
        echo -e "${GREEN}✓${NC} $1/"
        ((PASSED++))
    else
        echo -e "${RED}✗${NC} FALTA: $1/"
        ((FAILED++))
    fi
}

echo "📁 Estrutura de Arquivos:"
echo "========================="

echo ""
echo "📄 Documentação:"
check_file "00_LEIA_PRIMEIRO.md"
check_file "README.md"
check_file "QUICKSTART.md"
check_file "DEVELOPMENT.md"
check_file "ESTRUCTURA.md"
check_file "SUMARIO_ENTREGA.md"

echo ""
echo "🔧 Configuração:"
check_file ".env.example"
check_file ".gitignore"
check_file "conftest.py"
check_file "requirements.txt"

echo ""
echo "🐍 Código Python (app/):"
check_file "app/__init__.py"
check_file "app/main.py"
check_file "app/config.py"
check_file "app/database.py"
check_file "app/models.py"
check_file "app/schemas.py"
check_file "app/utils.py"
check_file "app/cert_handler.py"
check_file "app/legacy/__init__.py"
check_file "app/legacy/sefaz_client.py"
check_file "app/dist_parser.py"
check_file "app/services/storage_service.py"

echo ""
echo "🐍 Routers & Services:"
check_file "app/routers/__init__.py"
check_file "app/routers/ui.py"
check_file "app/routers/sync.py"
check_file "app/routers/documents.py"
check_file "app/services/__init__.py"
check_file "app/services/sync_service.py"
check_file "app/services/document_service.py"

echo ""
echo "🎨 Frontend:"
check_file "templates/base.html"
check_file "templates/index.html"
check_file "templates/documents.html"
check_file "static/style.css"

echo ""
echo "🧪 Testes:"
check_file "tests/__init__.py"
check_file "tests/test_health.py"
check_file "tests/test_integration.py"

echo ""
echo "🚀 Scripts:"
check_file "start.bat"
check_file "start.sh"

echo ""
echo "📊 Diretórios:"
check_dir "app"
check_dir "app/legacy"
check_dir "app/routers"
check_dir "app/services"
check_dir "templates"
check_dir "static"
check_dir "data"
check_dir "logs"
check_dir "tests"

echo ""
echo "========================="
echo "📊 RESULTADO:"
echo -e "${GREEN}✓ Passaram: $PASSED${NC}"
if [ $FAILED -gt 0 ]; then
    echo -e "${RED}✗ Falharam: $FAILED${NC}"
else
    echo -e "${GREEN}✓ Nenhuma falha!${NC}"
fi
echo ""

if [ $FAILED -eq 0 ]; then
    echo -e "${GREEN}🎉 TUDO OK! Projeto pronto para usar!${NC}"
    exit 0
else
    echo -e "${YELLOW}⚠️  Verifique os arquivos faltantes acima.${NC}"
    exit 1
fi
