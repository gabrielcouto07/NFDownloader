# Fiscal Downloader

Aplicação desktop Windows para automação assistida do Portal Nacional da NFS-e.

O produto abre um navegador visível controlado pelo Playwright. Login, escolha de certificado,
senha, Gov.br, MFA, CAPTCHA e qualquer confirmação são realizados manualmente pelo usuário no
navegador. O aplicativo não lê certificado, não captura credenciais e não registra dados da
sessão.

## Estado desta entrega

Disponível:

- interface desktop PySide6;
- instância única por computador;
- abrir e fechar o portal;
- navegador visível com perfil local dedicado;
- bloqueio de duas instâncias do navegador;
- detecção automática do Dashboard autenticado por URL e marcador estrutural validado;
- polling de autenticação fora da thread principal da interface;
- limpeza confirmada da sessão local;
- filtros visuais de tipo, período, formato e notas canceladas;
- consulta assistida de Notas Recebidas/Emitidas no worker do Playwright;
- leitura sanitizada da tabela e exibição das notas encontradas na interface;
- período máximo validado em 30 dias;
- seleção e validação de pasta local, mapeada ou UNC acessível;
- SQLite local somente para histórico/preferências da nova arquitetura;
- validação independente de XML e PDF;
- nomes de arquivo seguros para Windows;
- modo acompanhado com Playwright Inspector.

Ainda não disponível:

- download de XML ou PDF;
- empacotamento PyInstaller.

Os filtros e o botão `Consultar notas` são liberados quando o Dashboard autenticado é detectado.
A consulta navega para a tela selecionada, preenche as datas, aciona `Filtrar`, aguarda a tabela
estabilizar, percorre a paginação tradicional e exibe todas as notas retornadas pelo portal. O
download ainda não é iniciado nesta etapa.

## Instalação no Windows

Requisitos: Python 3.11 ou superior e acesso para instalar o Chromium do Playwright.

```powershell
cd C:\caminho\para\nfe_downloader
.\install_desktop.bat
```

O script cria `venv`, instala `requirements.txt`, instala o Chromium compatível e executa a
verificação de dependências.

## Configuração

O `.env` é opcional e nunca deve ser versionado. Para configurar o portal:

```powershell
Copy-Item .env.example .env
```

A URL operacional confirmada é:

```env
PORTAL_BASE_URL=https://www.nfse.gov.br/EmissorNacional/Login
```

Não inclua usuário, senha, token ou parâmetro na URL. O domínio precisa pertencer à lista
`PORTAL_ALLOWED_HOSTS`.

As configurações de timeout/polling, perfil, temporários, diagnósticos, retries e período máximo estão
documentadas em `.env.example`. Não existem aliases duplicados para os domínios permitidos.

## Iniciar o desktop

Forma direta solicitada:

```powershell
.\venv\Scripts\python.exe .\scripts\run_desktop.py
```

Atalho Windows:

```powershell
.\run_desktop.bat
```

Nenhum servidor HTTP ou Uvicorn é iniciado.

## Fluxo disponível

1. Abra o aplicativo.
2. Clique em `Abrir Portal`.
3. Faça login e selecione o certificado manualmente no navegador.
4. Resolva manualmente qualquer verificação apresentada.
5. Aguarde a detecção automática do Dashboard; o status muda para `Autenticado` e os filtros são
   liberados em poucos segundos.
6. Escolha o período e clique em `Consultar notas`; o aplicativo tenta abrir a tela de recebidas ou
   emitidas e mostra os resultados na tabela.
7. `Verificar sessão` apenas força uma leitura imediata, sem confirmação manual de login.
8. Escolha uma pasta de destino e feche o portal pelo aplicativo ao terminar.

O login continua integralmente humano. Somente a detecção do resultado da autenticação é
automática e usa a rota `/EmissorNacional/Dashboard`, ausência da tela de login e pelo menos um
marcador estrutural confirmado.

## Inspeção acompanhada

```powershell
.\venv\Scripts\python.exe .\scripts\run_portal_poc.py --inspect
```

Esse modo informa explicitamente que a execução está pausada. Depois de clicar em `Resume`, o
script reavalia imediatamente a página atual e cria o checklist/inventário sanitizado. Ele
não exporta HTML, tabela, cookies, tokens ou conteúdo fiscal. Consulte
[PORTAL_AUTOMATION_POC.md](PORTAL_AUTOMATION_POC.md).

## Testes

```powershell
.\venv\Scripts\python.exe -m pytest tests -q
```

A suíte cobre navegador visível, login manual, Dashboard, prioridade de CAPTCHA/sessão expirada,
polling e cancelamento, sinais Qt, responsividade, perfil/locks, destino, UNC, período, nomes,
validação XML/PDF, sanitização e ausência estrutural da arquitetura removida.

## Estrutura atual

```text
app/
  desktop/       # janela, widgets e controlador Qt/Playwright
  domain/        # modelos e enums sem dependência de UI
  downloads/     # destino, nomes, validação e quarentena
  persistence/   # SQLite local de operações, itens e preferências
  portal/        # navegador, sessão, estado, perfil e registro de seletores
scripts/
  run_desktop.py
  run_portal_poc.py
tests/
  desktop/
  downloads/
  portal/
```

## Segurança e rollback

- perfil, temporários, diagnósticos, bancos, logs, ambientes e segredos são ignorados;
- não existe configuração de senha ou arquivo de certificado no código ativo;
- o perfil nunca deve ser copiado para rede;
- o histórico Git não foi reescrito;
- rollback: tag `pre-portal-refactor-20260713`.

Documentos da migração:

- [PROJECT_CLEANUP_PLAN.md](PROJECT_CLEANUP_PLAN.md)
- [SECURITY_CLEANUP_REQUIRED.md](SECURITY_CLEANUP_REQUIRED.md)
- [DESKTOP_MIGRATION_REPORT.md](DESKTOP_MIGRATION_REPORT.md)
- [PORTAL_REFACTOR_ANALYSIS.md](PORTAL_REFACTOR_ANALYSIS.md)
