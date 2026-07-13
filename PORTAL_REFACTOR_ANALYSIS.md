# Análise da refatoração para o Portal Nacional da NFS-e

Data da auditoria: 13/07/2026  
Repositório auditado: `gabrielcouto07/NFDownloader`  
Branch auditada: `main`  
Commit de origem: `f3984c1` (`Improve NFSe file reporting and naming`)  
Referência de rollback criada: tag `pre-portal-refactor-20260713`

## 1. Escopo e linha de base

Esta auditoria foi concluída antes de qualquer mudança de comportamento. Foram lidos integralmente os arquivos centrais solicitados, todos os testes, templates, scripts auxiliares, `.env.example`, `requirements.txt`, o guia de bloqueio/certificado e a documentação operacional existente.

Linha de base executada no ambiente virtual do projeto:

```text
Python 3.11.9
105 passed in 22.53s
```

Nenhum teste real foi executado contra o Portal Nacional, ADN ou SEFAZ. A suíte usa mocks e diretórios temporários.

O diretório externo `DownloaderNF` mantém `nfe_downloader` como submódulo. O repositório efetivamente alterado é o repositório aninhado `nfe_downloader`. Antes desta auditoria, o submódulo já estava em um commit posterior ao ponteiro registrado no repositório externo; essa condição preexistente deve ser preservada até uma decisão explícita sobre a atualização do ponteiro no repositório pai.

## 2. Resumo executivo

O fluxo principal atual é inseparável de ADN/NSU: a UI chama `/sync/manual` ou o worker, `NfseService` resolve um cursor, `NfseClient` consulta `/DFe/{NSU}`, os documentos são filtrados depois da distribuição e os estados são persistidos simultaneamente em SQLite e JSON. A arquitetura também mantém um fluxo SEFAZ legado em `SyncService`/`SefazClient`.

A migração deve ser aditiva e protegida por `PORTAL_AUTOMATION_ENABLED`. A primeira implementação não deve substituir a UI nem desativar o worker: ela deve apenas introduzir uma POC isolada, com navegador visível, perfil dedicado, login totalmente manual e sem consulta/download. A substituição do fluxo principal só pode ocorrer depois da descoberta dos seletores reais e da validação controlada de consulta de um dia e download unitário.

Principais conclusões:

- `storage_service.py`, o parser de XML, a validação de PDF, as rotas de leitura de documentos, FastAPI/Jinja2 e parte da infraestrutura SQLite são reaproveitáveis.
- `nfse_client.py`, `nfse_service.py`, `sync_worker.py`, `state_service.py`, as rotas `/sync` e grande parte dos modelos/schemas atuais são acoplados a NSU e não devem ser chamados pelo novo módulo.
- Não existe Alembic. As alterações de esquema são feitas por `create_all` e `ALTER TABLE` ad hoc em `app/database.py`; isso aumenta o risco da futura migração e exige uma estratégia de backup/rollback explícita.
- `Document.nsu` é obrigatório no ORM e no schema de saída. Torná-lo opcional exige alteração coordenada no modelo, schema, manutenção SQLite e testes.
- O startup atual instancia `NfseClient`, prepara certificado A1 e publica dados de ADN no `/health`. A ativação futura do portal deve desacoplar esse bootstrap, sem remover imediatamente o caminho antigo.

## 3. Fluxo atual

### 3.1 Startup

1. `app/main.py` configura logging e valida/cria a árvore de storage.
2. `init_db()` cria tabelas e aplica correções incrementais de colunas.
3. O startup valida configurações SEFAZ/certificado A1, prepara arquivos PEM temporários persistentes e instancia `NfseClient`.
4. A aplicação inclui UI, `/sync` e `/api/sync`, `/documents` e `/api/storage`.
5. No shutdown, o `sync_worker` é encerrado.

### 3.2 Consulta/download NFS-e principal

1. A home ou a grade envia período, tipo, XML/PDF e busca textual a `/sync/manual`.
2. `NfseService.run_download()` adquire um lock de processo e um lock em arquivo.
3. O serviço valida o período de até 30 dias e consulta cooldown/rate limit.
4. `_resolve_sequential_start_nsu()` lê/cria `NfseCursorState` e pode importar o estado JSON legado.
5. `NfseClient.list_documents()` usa mock ou consulta a distribuição ADN a partir de NSU.
6. No modo `smart`, o cliente também contém busca direta, busca binária, hints anuais e expansões de janela.
7. Os XMLs distribuídos são descompactados e só depois filtrados por direção, período e texto.
8. O progresso é persistido no banco e em JSON após cada lote.
9. `NfseService` salva XML, resolve PDF oficial/fallback e indexa cada arquivo em `Document`.
10. A resposta expõe contagens, NSUs, progresso, caminhos e avisos para a UI.

### 3.3 Worker

`NfseSyncWorker` executa ciclos de `NfseService.run_download()`, observa o estado JSON de rate limit, aguarda entre ciclos e expõe snapshot em memória. O worker é controlado pelas rotas `/sync/start`, `/sync/status` e `/sync/stop`.

### 3.4 Fluxo legado adicional

`SyncService`, `app/legacy/sefaz_client.py` e `app/dist_parser.py` implementam distribuição DF-e SEFAZ/SOAP, controles de `cStat`, cursor e consulta direta por chave. Esse conjunto não é o caminho NFS-e principal registrado em `app/main.py`, mas permanece no repositório e nos testes de compatibilidade.

### 3.5 Listagem local

`/documents` consulta somente o SQLite. `/documents/{id}/download` serve o arquivo já salvo. A grade não consulta o portal: ela lista e exporta o que existe no storage.

## 4. Classes e responsabilidades atuais

| Componente | Responsabilidade atual | Dependência de NSU/ADN | Destino na migração |
|---|---|---:|---|
| `NfseClient` | ADN, mTLS, `/DFe/{NSU}`, filtros pós-distribuição, XML/PDF oficial | Total | Descontinuar e remover após validação do portal |
| `NfseService` | Orquestra cursor, rate limit, lock, download, persistência e resposta | Total | Substituir por serviços do portal; não reutilizar no módulo novo |
| `NfseSyncWorker` | Polling incremental em segundo plano | Total | Desabilitar na etapa de transição e remover depois |
| `StateService` | JSON de NSU, progresso incremental e rate limit | Total | Não usar no portal; remover depois da estabilização |
| `SyncService` | Fluxo legado SEFAZ/DF-e e recuperação administrativa | Total | Manter somente para rollback até remoção definitiva |
| `SefazClient`/`DistributionParser` | SOAP DF-e legado e parser `docZip` | Total | Remover junto do legado, se não houver outro consumidor |
| `LockService` | Serialização por arquivo com dono/horário | Parcial | Reaproveitar conceito; criar lock local específico do perfil/operação do portal |
| `StorageService` | Estrutura final, colisão, hash parcial, PDF temporário/quarentena | Parcial | Reaproveitar e separar mover/validar/nomear |
| `PdfService` | PDF oficial ADN e geração local | Parcial | Reaproveitar somente validadores; não usar resolução ADN no portal |
| `PdfRegenerationService` | Regeneração local a partir de XML salvo | Baixa | Manter como ferramenta administrativa separada |
| `NfseXmlParser` | Extração de metadados de XML NFS-e | Nenhuma estrutural | Reaproveitar na validação/metadados do XML baixado |
| `DocumentService` | Consultas simples em `Document` | Método por NSU | Adaptar para identificadores do portal e hashes |
| `CertificateHandler` | Extrai A1 e prepara PEM para mTLS | Ligado à API antiga | Não usar no login do portal; manter apenas no legado durante transição |
| `Document` | Índice por arquivo salvo | `nsu` obrigatório | Migrar de forma compatível e preservar dados |
| `AppState`/`NfseCursorState`/`SyncLog` | Cursores e telemetria antiga | Total | Preservar inicialmente; remover em migração posterior |

## 5. Rotas atuais

As rotas do router de sincronização são publicadas duas vezes, sob `/sync` e `/api/sync`.

| Método e rota | Função atual | Migração |
|---|---|---|
| `GET /` | Painel NSU/ADN | Trocar somente após validação real do portal |
| `GET /documents/view` | Grade local | Reaproveitar/adaptar |
| `GET /health` | Saúde, certificado e endpoints ADN | Ampliar com estado do portal; remover dados ADN apenas ao final |
| `GET /sync/status` e `/api/sync/status` | Worker/cursor | Deprecar |
| `POST /sync/start` e `/api/sync/start` | Inicia worker | Desabilitar na etapa 10 |
| `POST /sync/stop` e `/api/sync/stop` | Para worker | Deprecar |
| `POST /sync/manual` e `/api/sync/manual` | Consulta e baixa via ADN | Não reutilizar no portal |
| `POST /sync/download` e `/api/sync/download` | Job ADN assíncrono | Não reutilizar no portal |
| `GET /sync/download/{job_id}` | Status do job ADN | Não reutilizar no portal |
| `GET /sync/lock-status` | Lock antigo | Manter apenas para compatibilidade |
| `POST /sync/reset-confirmed` | Reset de NSU | Remover ao final |
| `POST /sync/admin/reset-nsu` | Reset administrativo de NSU | Remover ao final |
| `GET /documents` | Lista índice local | Reaproveitar |
| `GET /documents/export` | Exporta ZIP local | Reaproveitar com limites |
| `POST /documents/regenerate-pdfs` | Regeneração local | Manter separado do portal |
| `GET /documents/{id}` | Metadados | Reaproveitar |
| `GET /documents/{id}/download` | Serve arquivo | Evoluir para `/xml` e `/pdf` sem quebrar compatibilidade |
| `GET /api/storage/audit` | Auditoria de pastas | Reaproveitar |
| `POST /api/storage/rebuild` | Garante estrutura | Revisar nome/descrição; atualmente não migra arquivos |

Rotas novas planejadas, sem reaproveitar `/sync`:

- `POST /portal/browser/open`
- `POST /portal/browser/close`
- `GET /portal/status`
- `POST /portal/session/wait`
- `POST /portal/session/reset`
- `POST /portal/query`
- `GET /portal/operations/{id}`
- `POST /portal/operations/{id}/download`
- `POST /portal/operations/{id}/cancel`

## 6. Tabelas atuais

### `app_state`

Estado agregado de sincronização. Contém `last_nsu`, `last_max_nsu`, `last_nsu_consumed`, `last_max_nsu_seen`, bloqueios, código/mensagem de erro e flags de inconsistência.

### `nfse_cursor_state`

Cursor por CNPJ/tipo/ambiente. Contém último NSU consumido, datas do último lote, contadores e motivo de parada.

### `documents`

Índice de um arquivo XML ou PDF. `nsu` é atualmente `NOT NULL`. XML e PDF da mesma nota são linhas distintas. Já contém chave, emitente, tomador, emissão, formato, caminho, nome e status.

### `sync_logs`

Auditoria do fluxo antigo. Registra NSU pedido/respondido, endpoint, filtros, estados anterior/posterior, contadores e erro.

Não há tabela de operação do portal nem relação entre uma operação e seus itens. Também não existe um mecanismo formal de migrations/versions.

## 7. Arquivos dependentes de NSU/ADN

### Núcleo a desativar/remover depois da validação

- `app/clients/nfse_client.py`
- `app/services/nfse_service.py`
- `app/services/sync_worker.py`
- `app/services/state_service.py`
- `app/services/sync_service.py`
- `app/legacy/sefaz_client.py`
- `app/dist_parser.py`
- `app/routers/sync.py`

### Arquivos que exigem adaptação

- `app/main.py`
- `app/config.py`
- `app/models.py`
- `app/schemas.py`
- `app/database.py`
- `app/services/storage_service.py`
- `app/services/document_service.py`
- `app/services/pdf_service.py`
- `app/services/pdf_regeneration_service.py`
- `app/services/lock_service.py`
- `app/routers/ui.py`
- `templates/index.html`
- `templates/documents.html`
- `README.md`
- `.env.example`
- `start.bat`, `start.sh` e `validate.sh`
- `GUIA_BLOQUEIO_CERTIFICADO_NFSE.md`
- `Tutorial pro código.txt`

### Testes fortemente acoplados ao fluxo antigo

- `tests/test_nfse_client.py`
- `tests/test_nfse_service.py`
- grande parte de `tests/test_integration.py`
- partes de `tests/test_health.py`, `tests/test_pdf_service.py`, `tests/test_pdf_regeneration_service.py` e `tests/test_storage_service.py`

Os testes antigos devem permanecer enquanto o código de rollback existir, mas a nova suíte do portal precisa comprovar que nenhum arquivo em `app/portal_automation` importa ou chama o cliente antigo.

## 8. Componentes reaproveitáveis

Reaproveitamento direto ou com pequenas adaptações:

- bootstrap FastAPI, Jinja2, static files e estrutura de routers;
- configuração por `pydantic-settings` e resolução de caminhos relativos/UNC;
- engine SQLite, `SessionLocal`, WAL e `busy_timeout`;
- estrutura final `NFSE/RECEBIDAS|EMITIDAS/XML|PDF`;
- suporte de storage a caminho UNC;
- SHA-256, colisão, escrita temporária e quarentena existentes como base;
- `NfseXmlParser` para metadados e verificação estrutural de XML;
- `validate_pdf_bytes`/`validate_pdf_file` com `pypdf`;
- listagem, exportação e download dos documentos já salvos;
- utilitários de data brasileira, timezone e logging;
- conceito de lock com identificação de usuário/máquina;
- testes de storage, PDF, parser e endpoints locais que não dependem de ADN.

Reaproveitamento condicionado a refatoração:

- `Document`: preservar linhas existentes, tornar `nsu` opcional e adicionar identidade/caminhos/hashes do portal;
- `StorageService`: extrair `DownloadNamer`, `DownloadValidator` e `DownloadMover`; evitar deduplicação apenas por fragmento de nome;
- `LockService`: não reutilizar o timeout fixo de 10 minutos nem o arquivo nomeado `nfse_download.lock` para controlar o perfil persistente;
- logging: adicionar sanitização de URL/HTML e proibir cookies, tokens e headers de autenticação.

## 9. Componentes a remover ao final

Somente depois de operação real validada e migration separada:

- cliente ADN e endpoints `/DFe/{NSU}`;
- busca binária, busca smart, hints anuais e offsets de expansão;
- worker/polling incremental;
- `StateService` e JSONs `last_nsu_*`/`sync_progress_*`;
- `NfseCursorState` e colunas de cursor em `AppState`/`SyncLog`;
- rotas e schemas de reset de NSU;
- configurações `NFSE_*` obsoletas listadas no briefing;
- autenticação mTLS/certificado A1 do fluxo NFS-e, se não houver outro consumidor legítimo;
- documentação de ADN, rate limit e bloqueio do certificado;
- testes que afirmam comportamento de NSU, após o fim da janela de rollback;
- fluxo SEFAZ legado, se confirmado que não atende outra família fiscal em produção.

## 10. Riscos da migração

| Risco | Impacto | Mitigação |
|---|---|---|
| Seletores do portal ainda desconhecidos | Cliques incorretos ou layout quebrado | Não inventar seletores; usar `TODO_PORTAL_SELECTOR`, Inspector/codegen e fixtures locais |
| URL operacional ainda não confirmada | Navegação para endereço errado | Base configurável; validar origem; confirmar manualmente antes de fixar default |
| Mudanças/CAPTCHA/MFA no portal | Operação pausada | Navegador visível e ação humana obrigatória; nenhuma tentativa de bypass |
| Perfil persistente concorrente/corrompido | Chromium não inicia ou sessão se mistura | Perfil dedicado local, lock exclusivo, ação explícita de limpar sessão |
| Tokens/cookies em logs/diagnósticos | Incidente de segurança | Nunca serializar contexto; sanitizar URL/HTML; testes de ausência de segredos |
| FastAPI centralizado abre browser na sessão errada do Windows | Usuário não vê o navegador | Documentar execução interativa; uma instância/usuário por vez; validar no ambiente alvo |
| Download Playwright e pasta UNC | Arquivo parcial/permissão | Temporário local por operação, validação, hash e movimento atômico para UNC |
| Deduplicação atual por nome gera falso positivo | Nota diferente pode ser ignorada | Priorizar chave/ID do portal/composição/hash e validar arquivo existente |
| `Document.nsu NOT NULL` | Falha ao indexar downloads do portal | Migration compatível antes do primeiro download persistido |
| Ausência de Alembic | Rollback de banco frágil | Introduzir migrations versionadas ou script transacional com backup verificado |
| Startup ainda prepara certificado/ADN | POC falha mesmo sem usar API | POC inicialmente isolada; depois condicionar bootstrap à feature flag |
| Testes antigos dominam a cobertura | Regressões do portal passam despercebidas | Nova suíte por módulo/fixture e guard contra ADN/NSU no namespace novo |
| Termos de uso/limites operacionais | Suspensão ou uso indevido | Confirmar autorização, manter ritmo humano/controlado e documentar responsabilidade |
| Submódulo externo aponta para commit anterior | Entrega incompleta no repositório pai | Atualizar o ponteiro apenas em ação separada e consciente |

## 11. Estratégia de rollback

1. A tag `pre-portal-refactor-20260713` aponta para o código anterior à introdução da automação.
2. O fluxo novo começa atrás de `PORTAL_AUTOMATION_ENABLED=false` por padrão.
3. Nenhuma tabela/coluna/arquivo legado será removido na introdução e validação do portal.
4. O worker e as rotas `/sync` permanecem disponíveis até a decisão formal da etapa de desativação.
5. Toda migration de banco deve preservar dados e ter caminho de downgrade; antes dela, deve ser criado backup consistente do SQLite com os arquivos WAL considerados.
6. O perfil do navegador e downloads temporários são locais, ignorados pelo Git e fora do storage de rede.
7. Em falha da POC, desabilitar a feature flag e retornar ao fluxo/tag anterior sem converter dados.
8. A remoção definitiva ocorrerá em commit e migration separados, depois de período de observação real.

## 12. Plano de migração em etapas

### Etapa 1 — Auditoria

- concluída neste documento;
- baseline: 105 testes aprovados;
- nenhuma alteração de comportamento.

### Etapa 2 — POC de navegador e login manual

- adicionar Playwright;
- abrir Chromium/Chrome visível em contexto persistente dedicado;
- bloquear uso concorrente do perfil;
- navegar apenas para URL configurada e validada;
- aguardar login/CAPTCHA/MFA/certificado totalmente manuais;
- fechar ou manter navegador conforme configuração;
- não consultar notas e não baixar arquivos.

Critério de saída: navegador abre no Windows, perfil é dedicado e a POC alcança estado de autenticação manualmente confirmado sem registrar sessão.

### Etapa 3 — Descoberta de seletores reais

- criar `PORTAL_SELECTOR_DISCOVERY.md`;
- capturar seletores com Inspector/codegen/DevTools;
- centralizar seletores confirmados;
- criar fixtures locais de login, autenticado, recebidas, CAPTCHA e erro.

Critério de saída: tela de Notas Recebidas detectada por evidência de página, não apenas URL.

### Etapa 4 — Consulta de um dia

- validar datas no frontend/backend;
- preencher Data Inicial/Data Final e Filtrar;
- ler uma página e depois paginação;
- separar consulta de download;
- nenhum download em lote.

### Etapa 5 — Download unitário controlado

- pedir confirmação humana;
- baixar XML e PDF de uma única nota;
- validar, colocar temporário/quarentena e gerar diagnóstico seguro;
- não alterar ainda o banco principal na POC operacional.

### Etapa 6 — Storage e banco

- migration aditiva para `Document` e novas tabelas `PortalOperation`/`PortalOperationItem`;
- nomenclatura Windows-safe;
- deduplicação por identificadores/hashes;
- movimento atômico para caminhos finais/UNC.

### Etapa 7 — Lote, cancelamento e progresso

- operação idempotente;
- limite configurável;
- retries limitados;
- lock e cancelamento;
- resumo por item.

### Etapa 8 — UI e rotas `/portal`

- abrir/fechar portal, status, consulta, resultado e download separados;
- polling de 1–2 segundos;
- mensagens de ação humana e sessão expirada.

### Etapa 9 — Migração e ativação controlada

- ativar feature flag em ambiente real autorizado;
- validar recebidas, emitidas, múltiplas páginas, XML/PDF e UNC;
- manter telemetria sem dados de sessão.

### Etapa 10 — Desativação do antigo

- tornar portal a UI principal;
- parar worker;
- desabilitar rotas antigas;
- marcar módulos como deprecated.

### Etapa 11 — Remoção definitiva

- remover ADN/NSU, migrations antigas, configurações, documentação e testes obsoletos;
- atualizar README e guia operacional;
- manter tag de rollback e relatório final da migração.

## 13. Limite desta entrega

Após esta auditoria, a única implementação autorizada é a Etapa 2: POC de navegador e login manual. Não serão implementados neste ciclo consulta por data, seletores presumidos, paginação, download unitário, download em lote, novas tabelas ou substituição da UI principal.
