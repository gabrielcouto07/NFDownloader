# Plano de limpeza do projeto

Data: 13/07/2026

Branch: `refactor/portal-automation`

Tag de rollback confirmada: `pre-portal-refactor-20260713`

## Princípios

- O código anterior continuará recuperável pela tag, não por módulos mortos no produto novo.
- Nenhum arquivo é removido antes deste plano e do baseline de testes.
- XML/PDF, destino, perfil e preferências são locais; não existe pasta de rede obrigatória.
- O desktop não importa FastAPI, ADN, certificado, worker ou estado incremental.
- Seletores reais e downloads ficam fora desta entrega.

## Classificação dos arquivos versionados

### Manter

| Arquivo | Motivo |
|---|---|
| `.gitignore` | Barreira de segredos e artefatos locais; será endurecida. |
| `app/__init__.py` | Raiz do pacote Python. |
| `data/.gitkeep` | Preserva somente a pasta técnica vazia. |
| `PORTAL_REFACTOR_ANALYSIS.md` | Registro histórico da decisão e rollback. |
| `PORTAL_AUTOMATION_POC.md` | Registro da POC; será atualizado para apontar ao desktop. |
| `SECURITY_CLEANUP_REQUIRED.md` | Registro obrigatório de segurança. |
| `PROJECT_CLEANUP_PLAN.md` | Gate obrigatório antes da remoção. |

### Adaptar

| Arquivo atual | Destino/responsabilidade |
|---|---|
| `.env.example` | Somente portal, perfil, temporário, banco local e preferências; sem certificado/CNPJ/API. |
| `README.md` | Manual do produto desktop e comando `python scripts/run_desktop.py`. |
| `requirements.txt` | Remover FastAPI/Uvicorn/Jinja/httpx/requests/crypto/reportlab e incluir PySide6. |
| `app/config.py` | Configuração desktop mínima, sem qualquer campo da distribuição antiga. |
| `app/portal_automation/*` | Mover para `app/portal/*`, preservar navegador visível, lock e login manual. |
| `app/services/nfse_parser.py` | Extrair validação XML reutilizável para `app/downloads/validator.py`. |
| `app/services/pdf_service.py` | Preservar somente validação com `pypdf`; remover cliente e geração fallback. |
| `app/services/storage_service.py` | Separar destino, escrita segura, nomenclatura, deduplicação e quarentena. |
| `app/utils.py` | Preservar apenas sanitização de nomes e logging sem segredos. |
| `conftest.py` | Reduzir ao bootstrap de testes; remover banco/serviços web antigos. |
| `scripts/run_portal_poc.py` | Adaptar imports para `app.portal`; adicionar `--inspect` sem seletores inventados. |
| `tests/test_portal_automation_poc.py` | Mover para `tests/portal` e adaptar ao namespace definitivo. |
| `tests/test_storage_service.py` | Substituir por testes de destino/naming/validação novos. |
| `tests/test_storage_audit.py` | Preservar apenas regras locais úteis; remover endpoints FastAPI. |
| `tests/test_pdf_service.py` | Preservar casos de PDF válido/inválido; remover cliente ADN e fallback. |

### Substituir

| Arquivo atual | Substituição |
|---|---|
| `app/database.py`, `app/models.py` | `app/persistence/database.py` e modelos apenas de operação/item/preferência. |
| `app/main.py` | `app/desktop/main.py` e `scripts/run_desktop.py`. |
| `start.bat` | `run_desktop.bat`. |
| `start.sh` | Sem equivalente operacional; produto é Windows desktop. |
| `validate.sh` | Suíte `pytest` e smoke de import desktop. |
| `tests/test_integration.py` | Testes de integração dos controladores desktop sem servidor HTTP. |
| `tests/test_health.py` | Smoke de inicialização desktop sem FastAPI. |
| `tests/test_pdf_regeneration_service.py` | Testes diretos do validador/quarentena, sem endpoint ou geração artificial. |

### Remover — NSU, ADN, certificado, worker e legado fiscal

| Arquivo | Acoplamento exclusivo |
|---|---|
| `app/cert_handler.py` | Leitura de PFX, senha e extração de chave para mTLS. |
| `app/clients/__init__.py`, `app/clients/nfse_client.py` | Cliente ADN, distribuição, busca e download por API. |
| `app/constants.py` | Hints e offsets de busca incremental. |
| `app/dist_parser.py` | Parser de distribuição DF-e. |
| `app/legacy/__init__.py`, `app/legacy/sefaz_client.py` | Cliente SOAP/certificado legado. |
| `app/services/nfse_service.py` | Orquestração integral por estado incremental. |
| `app/services/state_service.py` | Estado JSON/cursor/rate limit. |
| `app/services/sync_service.py` | Sincronização SEFAZ antiga. |
| `app/services/sync_worker.py` | Polling em background. |
| `app/services/lock_service.py` | Lock da sincronização; o perfil já possui lock local próprio. |
| `app/services/document_service.py` | Índice antigo acoplado ao modelo de documento pré-baixado. |
| `app/services/pdf_regeneration_service.py` | Regeneração a partir do storage obrigatório antigo. |
| `tests/test_cert_handler.py` | Exercita leitura de certificado/senha. |
| `tests/test_nfse_client.py`, `tests/test_nfse_service.py` | Contrato da distribuição antiga. |
| `tests/test_sefaz_client_mock.py` | Cliente legado removido. |

### Remover — FastAPI e interface web

| Arquivo/diretório | Motivo |
|---|---|
| `app/routers/__init__.py`, `documents.py`, `storage.py`, `sync.py`, `ui.py` | Endpoints e polling HTTP obsoletos. |
| `app/schemas.py` | Schemas das rotas e sincronização antigas. |
| `templates/base.html`, `templates/index.html`, `templates/documents.html` | UI Jinja substituída por PySide6. |
| `static/style.css` | Estilo exclusivo da UI web. |

### Remover — scripts e documentação obsoletos

| Arquivo | Motivo |
|---|---|
| `reset_nfse_structure.py` | Reseta árvore fixa do sincronizador. |
| `GUIA_BLOQUEIO_CERTIFICADO_NFSE.md` | Guia de certificado/rate limit da API antiga. |
| `Tutorial pro código.txt` | Procedimento da arquitetura antiga e referências sensíveis. |
| `nfse_manual.pdf` | Manual técnico da integração antiga; não é necessário ao desktop. |

### Arquivar temporariamente fora do produto

Não haverá cópia versionada da arquitetura antiga: a tag é o arquivo de rollback. Bancos locais
antigos, se existirem, devem ser copiados manualmente pelo responsável antes da limpeza; não são
convertidos automaticamente para o novo histórico porque os significados das tabelas mudaram.

## Artefatos não versionados

| Item | Ação planejada |
|---|---|
| `nfe_downloader/venv/` | Manter como único ambiente virtual local ativo. |
| `DownloaderNF/.venv/` | Remover após verificar o caminho; é ambiente virtual duplicado. |
| `.pytest_cache/`, `__pycache__/`, `.pyc` | Remover; são caches regeneráveis. |
| `logs/`, `*.log`, `server_stdout.log`, `server_stderr.log` | Remover; não migrar conteúdo potencialmente sensível. |
| `data/*.db`, `*.db-wal`, `*.db-shm` | Remover depois de confirmar que não há banco a migrar. |
| `data/nfse_runtime/` | Remover junto com estados e locks antigos. |
| `data/browser_profile/` | Manter local e ignorado; contém sessão do navegador. |
| `data/downloads_temp/`, `data/portal_diagnostics/` | Manter ignorados e limpar somente por ação controlada. |
| `.env` | Manter ignorado e não imprimir; será opcional no desktop. |
| certificados/chaves | Nenhum encontrado no workspace atual; se aparecer, retirar do projeto sem versionar. |

## Estrutura alvo desta entrega

```text
app/
  desktop/
    application.py
    main_window.py
    controllers/portal_controller.py
    widgets/connection_panel.py
    widgets/filter_panel.py
    widgets/destination_panel.py
  portal/
    browser_manager.py
    session_manager.py
    state_detector.py
    selectors.py
    exceptions.py
  downloads/
    destination.py
    naming.py
    validator.py
    quarantine.py
  domain/
    enums.py
    note.py
    operation.py
  persistence/
    database.py
    models.py
    repositories.py
  config.py
scripts/
  run_desktop.py
  run_portal_poc.py
tests/
  desktop/
  portal/
  downloads/
```

## Gates de execução

1. Executar o baseline completo e confirmar a tag.
2. Commitar segurança e este plano antes de qualquer remoção.
3. Remover a arquitetura antiga em commit exclusivo.
4. Garantir que o código ativo não contém identificadores proibidos.
5. Criar o desktop mínimo e testes sem exigir FastAPI.
6. Executar a suíte após cada etapa; interromper em qualquer falha.

## Riscos pendentes

- a URL operacional e a evidência real de autenticação ainda não foram confirmadas;
- o fluxo do certificado/Windows só pode ser validado com operador presente;
- PySide6 e empacotamento aumentam o tamanho da instalação;
- remover o SQLite antigo elimina o índice local anterior, preservado apenas por backup/tag;
- o perfil persistente pode conter sessão sensível e nunca deve ser copiado para rede;
- seleção de pasta UNC deve ser validada no ambiente fiscal real;
- não existe seletor confirmado para consulta ou download nesta entrega.

## Resultado da execução

- segurança e plano foram versionados antes da remoção;
- baseline anterior: `116 passed`;
- arquitetura antiga removida no commit `15d9aa4`;
- validações de XML/PDF, destino, nomenclatura, perfil e persistência foram substituídas;
- FastAPI, servidor, interface web, worker, cliente fiscal e certificado saíram do código ativo;
- desktop mínimo criado no commit `b1e78f9`;
- caches, logs, bancos gerados e ambiente virtual externo duplicado foram removidos;
- `.env` local, perfil do navegador e o único `venv` do projeto foram preservados;
- consulta e download continuam bloqueados até validação acompanhada.
