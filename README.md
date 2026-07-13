# Fiscal Downloader

Aplicacao FastAPI local focada em download e organizacao de **NFS-e**, com foco principal em **recebidas**.

> **Migracao controlada:** o fluxo operacional abaixo ainda descreve a integracao ADN/NSU
> existente. A nova automacao do Portal Nacional esta limitada a uma POC isolada de navegador
> visivel e login manual; ela nao consulta nem baixa notas. Consulte
> [PORTAL_REFACTOR_ANALYSIS.md](PORTAL_REFACTOR_ANALYSIS.md) e
> [PORTAL_AUTOMATION_POC.md](PORTAL_AUTOMATION_POC.md).

O fluxo principal operacional e:

1. iniciar o worker de sincronizacao em segundo plano pela home
2. consultar a distribuicao oficial de NFS-e com o certificado da empresa
3. avancar incrementalmente por `NSU`, sempre a partir do `next_nsu` salvo
4. salvar XML/PDF automaticamente no ponto de rede quando houver documentos reais
5. deixar a grade listar apenas arquivos ja salvos localmente

`Emitidas` continua disponivel, mas `Recebidas` e o padrao da interface.

## Subir rapido

```powershell
cd nfe_downloader
.\start.bat
```

Antes de testar o fluxo real pela primeira vez, voce pode recriar a estrutura da pasta NFSE no mesmo caminho configurado pelo app:

```powershell
cd nfe_downloader
python .\reset_nfse_structure.py --execute
```

Se voce precisar da especificacao swagger oficial da NFS-e no futuro, baixe a partir de `https://adn.nfse.gov.br/swagger/v1/swagger.json`. O arquivo vazio `nfse_contribuintes_swagger.json` nao faz mais parte do repositorio.

## Como iniciar o sistema

1. abra um terminal na pasta `nfe_downloader`
2. execute `.\start.bat`
3. acesse `http://127.0.0.1:8001/`
4. confirme na tela se o ambiente esta em `REAL/PRODUCAO` ou no modo esperado
5. verifique o certificado exibido no painel
6. clique em `Iniciar sincronizacao` uma vez e acompanhe o painel

Se aparecer `ModuleNotFoundError`, rode:

```powershell
.\venv\Scripts\python.exe -m pip install -r requirements.txt
```

Se preferir manual:

```powershell
cd nfe_downloader
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe app\main.py
```

URLs:

- `http://127.0.0.1:8001/`
- `http://127.0.0.1:8001/health`
- `http://127.0.0.1:8001/sync/status`
- `http://127.0.0.1:8001/documents/view`

## Integracao real da NFS-e

Arquivos principais:

- `app/clients/nfse_client.py`
- `app/services/nfse_service.py`

No modo real, o app usa o canal oficial nacional da NFS-e para contribuinte:

- ambiente `producao`: `https://adn.nfse.gov.br/contribuintes`
- ambiente `homologacao`: `https://adn.producaorestrita.nfse.gov.br/contribuintes`
- DANFSe dedicado `producao`: `https://adn.nfse.gov.br/danfse`
- DANFSe dedicado `homologacao`: `https://adn.producaorestrita.nfse.gov.br/danfse`

Autenticacao aplicada:

- certificado A1 (`CERT_FILE` + `CERT_PASSWORD`)
- mTLS
- `Authorization: Bearer ...` apenas se `NFSE_API_TOKEN` estiver preenchido

Importante:

- a API oficial do contribuinte nao faz consulta direta por periodo
- ela distribui documentos em lotes incrementais por `NSU`
- o app estima o ponto de partida pelo periodo solicitado, baixa os XMLs oficiais do lote, interpreta cada documento e aplica os filtros de periodo, tipo e busca antes de salvar
- nao mantemos uma copia local versionada de `nfse_contribuintes_swagger.json`; se o swagger oficial for preciso no futuro, use `https://adn.nfse.gov.br/swagger/v1/swagger.json`

Por isso, a consulta real ainda usa NSU, mas a operacao normal e dirigida pelo periodo informado e nao deve varrer historico inteiro por padrao.

## Uso centralizado em rede

Rode o motor da API em uma unica instancia central, em um PC/servidor escolhido. Os usuarios acessam pelo navegador usando o IP dessa maquina, por exemplo `http://IP-DO-SERVIDOR:8001/`.

Nao rode a consulta oficial em 3 PCs ao mesmo tempo. Isso aumenta o risco de rate limit, concorrencia e duplicidade. A pasta de rede continua comum (`J:\TI\teste\FiscalDownloader`), e o lock compartilhado continua protegendo execucoes concorrentes.

O sistema nao automatiza nem tenta contornar CAPTCHA do portal. O caminho operacional suportado e API oficial ADN com certificado digital; o portal fica apenas como conferencia visual.

## Configuracao

O `.env` controla o comportamento principal.

Campos mais importantes:

```env
USE_MOCK_SEFAZ=false
SEFAZ_ENV=producao
COMPANY_CNPJ=12345678000195
CERT_FILE=./empresa.pfx
CERT_PASSWORD=suasenhaaqui
XML_STORAGE_DIR=J:\TI\teste\FiscalDownloader
NFSE_API_TIMEOUT_SECONDS=30
NFSE_SEARCH_MODE=cursor
NFSE_REAL_MAX_BATCHES=1
NFSE_REAL_MAX_BATCHES_PER_CYCLE=1
NFSE_MANUAL_SEARCH_MIN_BATCHES=1
NFSE_REAL_MAX_DOCS_PER_RUN=50
NFSE_MAX_EMPTY_FILTER_BATCHES=3
NFSE_REAL_BATCH_PAUSE_MS=0
NFSE_REAL_START_NSU=
NFSE_LOCK_TIMEOUT_MINUTES=30
NFSE_STOP_AFTER_FIRST_MATCH=false
NFSE_BACKGROUND_SYNC_ENABLED=true
NFSE_SYNC_INTERVAL_SECONDS=75
NFSE_STOP_WHEN_REACH_TARGET_PERIOD=true
NFSE_SAVE_ALL_RECEIVED_DFES=false
NFSE_RATE_LIMIT_DEFAULT_SECONDS=900
NFSE_GENERATE_PDF_FALLBACK=false
NFSE_VALIDATION_MODE=false
```

Observacoes:

- `NFSE_API_BASE_URL` e opcional. Se ficar vazio, o app usa automaticamente o endpoint oficial do ambiente.
- `NFSE_API_TOKEN` e opcional.
- `XML_STORAGE_DIR` define a raiz da rede onde tudo sera salvo.
- `NFSE_REAL_START_NSU` vazio faz o app continuar do `next_nsu` salvo em arquivo. Preencha esse campo so como override explicito de teste.
- `NFSE_SEARCH_MODE=cursor` e o padrao operacional seguro: segue o cursor salvo e evita sondagens extras de NSU.

## State, cooldown e lock

Arquivos operacionais gravados automaticamente em `data/nfse_runtime`:

- `state/last_nsu_<cnpj>_<tipo>_<ambiente>.json` guarda `last_nsu`, `next_nsu`, datas do ultimo lote e contadores.
- `state/rate_limit_<cnpj>_<ambiente>.json` guarda o bloqueio temporario quando a API oficial responde com `429`.
- `state/sync_progress_<cnpj>_<tipo>_<ambiente>.json` guarda o progresso visivel do periodo atual.
- `locks/nfse_download.lock` serializa a execucao entre usuarios.

Regras atuais:

- se houver `rate_limit` ativo, a UI desabilita o botao e o backend nao chama a API oficial
- o fluxo normal usa `NFSE_SEARCH_MODE=cursor`, seguindo o NSU salvo sem sondagens amplas
- o reset administrativo de NSU atualiza tanto o state legado quanto o cursor principal do banco
- detalhes para operacao diaria: [GUIA_BLOQUEIO_CERTIFICADO_NFSE.md](GUIA_BLOQUEIO_CERTIFICADO_NFSE.md)

## NFSe API Transition (July 2026)

- a API legada de geracao DANFSe sera descontinuada a partir de `2026-07-15`
- no download normal, PDF local a partir de XML fica desativado por padrao; o app salva PDF somente quando encontra um PDF oficial valido
- o endpoint `/contribuintes` continua sendo usado para distribuicao sequencial por NSU; a descontinuacao afeta o fluxo legado de DANFSe/PDF, nao a distribuicao
- os campos de CNPJ passaram a ser tratados como `string` em todo o sistema, preservando zeros a esquerda e futuros caracteres alfanumericos
- o parser local suporta os novos campos de IBS/CBS e ajustes da Nota Tecnica 009, mantendo compatibilidade com o layout anterior
- se houver lock ativo, outro usuario recebe mensagem de execucao em andamento e nao dispara nova consulta
- depois de cada lote HTTP 200, o `next_nsu` e salvo imediatamente
- o app tambem grava `sync_progress_<cnpj>_<tipo>_<ambiente>.json` com o ultimo intervalo de datas lido
- o worker usa `NFSE_SYNC_INTERVAL_SECONDS=75` entre ciclos; cada ciclo usa `NFSE_REAL_MAX_BATCHES_PER_CYCLE=1` por padrao
- se o ultimo lote ainda estiver em datas antigas, a tela informa que a consulta incremental ainda nao alcancou o periodo

## Fluxo principal da tela

1. a home envia o formulario para `/sync/start`
2. o worker retorna imediatamente e a UI passa a consultar `/sync/status` a cada 5 segundos
3. `NfseService` valida periodo, tipo e formatos em cada ciclo seguro
4. `NfseClient` consulta o mock local ou a API oficial por NSU
5. o app interpreta os XMLs oficiais e separa `recebidas`, `emitidas` e `indefinido`
6. XML e PDF oficiais sao salvos no storage; cache tecnico de XML bruto fica desativado por padrao
7. a grade mostra somente o que ja foi salvo e filtrado localmente

## Recebidas vs emitidas

- `Recebidas` = fluxo principal da tela
- `Emitidas` = opcao secundaria
- o campo `Tipo` envia `recebidas` ou `emitidas`
- no banco, os arquivos ficam com status `recebida` ou `emitida`

A classificacao real e feita a partir do XML oficial:

- se o CNPJ da empresa estiver no tomador, a nota entra como `recebida`
- se o CNPJ da empresa estiver no intermediario, a nota entra como `recebida`
- se o CNPJ da empresa estiver no prestador, a nota entra como `emitida`
- se o CNPJ da empresa nao aparecer nesses papeis, a nota fica `indefinido` e nao entra nas pastas finais

## Storage na rede

Arquivo principal:

- `app/services/storage_service.py`

Estrutura final:

- `NFSE/RECEBIDAS/XML`
- `NFSE/RECEBIDAS/PDF`
- `NFSE/EMITIDAS/XML`
- `NFSE/EMITIDAS/PDF`

Regras:

- as pastas sao criadas automaticamente
- o usuario nao escolhe pasta manualmente
- o app evita sobrescrita silenciosa
- se o arquivo ja estiver indexado e ainda existir no disco, o app pula o salvamento e registra isso no log

## Nome dos arquivos

Padrao adotado:

- `NFSE-XML-<AAAA-MM-DD>-<NUMERO>-<TOMADOR>.xml`
- `NFSE-PDF-<AAAA-MM-DD>-<NUMERO>-<TOMADOR>.pdf`

Regras de normalizacao:

- sem acentos
- espacos do tomador viram `_`
- sem caracteres invalidos do Windows
- nome do tomador em maiusculas, limitado a 30 caracteres

## ⚙️ Como alterar a pasta de destino dos downloads

O destino dos downloads e controlado pelo arquivo `.env`. Se o `.env` nao for usado, o valor padrao fica em `app/config.py`.

A variavel principal e:

```env
XML_STORAGE_DIR=J:\TI\teste\FiscalDownloader
```

Nao existem variaveis separadas para XML e PDF no fluxo atual; as duas pastas sao derivadas de `XML_STORAGE_DIR`.

O app usa essa pasta como raiz e salva automaticamente em:

- XML recebidas: `XML_STORAGE_DIR\NFSE\RECEBIDAS\XML`
- PDF recebidas: `XML_STORAGE_DIR\NFSE\RECEBIDAS\PDF`
- XML emitidas: `XML_STORAGE_DIR\NFSE\EMITIDAS\XML`
- PDF emitidas: `XML_STORAGE_DIR\NFSE\EMITIDAS\PDF`

Passo a passo:

1. Feche o app ou pare o servidor.
2. Abra o arquivo `.env`.
3. Altere a linha `XML_STORAGE_DIR=` para a pasta desejada.
4. No Windows, voce pode usar um caminho de unidade mapeada, por exemplo:

```env
XML_STORAGE_DIR=J:\TI\FiscalDownloader
```

5. Para rede/VM, prefira caminho UNC, porque a letra do drive pode mudar entre maquinas:

```env
XML_STORAGE_DIR=\\server\share\FiscalDownloader
```

6. Confirme que a pasta ja existe e que o usuario do Windows tem permissao de leitura e escrita.
7. Inicie o app novamente.

As pastas devem existir antes do uso; o app nao cria unidade de rede, compartilhamento do Windows nem letra mapeada. Em ambiente de VM, a letra `J:` pode nao existir mesmo quando funciona no computador local; por isso o caminho UNC costuma ser mais seguro.

## XML e PDF

- o XML vem da distribuicao oficial quando disponivel
- o PDF oficial e tentado pelos endpoints DANFSe configurados/oficiais
- quando o PDF oficial nao vem, o app nao salva um PDF inventado no download normal
- a geracao local a partir de XML continua disponivel apenas para rotinas explicitas de regeneracao/recuperacao

## Mensagens da UI

A tela principal e a grade mostram:

- quantidade encontrada
- quantidade salva
- XML salvos
- PDF salvos
- arquivos pulados
- falhas
- lotes oficiais processados

Popup curto para operacao:

- poucos arquivos: mostra o caminho salvo
- lote maior: mostra mensagem resumida de conclusao

Detalhes tecnicos continuam no log.

## Como testar em mock

1. deixe `USE_MOCK_SEFAZ=true`
2. abra `http://127.0.0.1:8001/`
3. mantenha `Tipo = Recebidas`
4. informe um periodo de ate 30 dias
5. marque `Baixar XML` e `Baixar PDF`
6. clique em `Iniciar download`
7. abra a grade em `/documents/view`
8. confirme os arquivos dentro da arvore `NFSE/RECEBIDAS`

## Como testar em modo real

1. configure `USE_MOCK_SEFAZ=false`
2. confira `SEFAZ_ENV`, `COMPANY_CNPJ`, `CERT_FILE` e `CERT_PASSWORD`
3. mantenha `NFSE_API_BASE_URL` vazio para usar o endpoint oficial automatico
4. deixe `NFSE_REAL_MAX_BATCHES=1` no primeiro teste real
5. escolha um periodo curto e use primeiro `Recebidas + XML`
6. clique uma vez e aguarde o retorno completo da tela
7. se houver `429`, respeite o horario informado no banner antes de tentar de novo
8. confirme se o state foi atualizado em `data/nfse_runtime/state/last_nsu_<cnpj>_recebidas_<ambiente>.json`
9. so depois aumente lotes ou habilite XML+PDF juntos; mantenha `NFSE_GENERATE_PDF_FALLBACK=false` se o objetivo for somente o PDF oficial do portal/servico

## Testes automatizados

```powershell
cd nfe_downloader
.\venv\Scripts\python.exe -m pytest tests -q
```
