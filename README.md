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
- confirmação manual do login;
- limpeza confirmada da sessão local;
- filtros visuais de tipo, período, formato e notas canceladas;
- período máximo validado em 30 dias;
- seleção e validação de pasta local, mapeada ou UNC acessível;
- SQLite local somente para histórico/preferências da nova arquitetura;
- validação independente de XML e PDF;
- nomes de arquivo seguros para Windows;
- modo acompanhado com Playwright Inspector.

Ainda não disponível:

- detecção automática do login por elemento real do portal;
- consulta de notas;
- leitura da tabela e paginação;
- download de XML ou PDF;
- empacotamento PyInstaller.

O botão `Consultar notas` permanece desabilitado intencionalmente. Essas funções dependem da
validação acompanhada dos elementos reais do portal e não serão simuladas.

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

As configurações de timeout, perfil, temporários, diagnósticos, retries e período máximo estão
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
5. Clique em `Verificar sessão` e confirme que concluiu o login.
6. Escolha uma pasta de destino.
7. Feche o portal pelo aplicativo ao terminar.

A confirmação de login ainda é humana. O estado não deve ser interpretado como detecção
automática por seletor.

## Inspeção acompanhada

```powershell
.\venv\Scripts\python.exe .\scripts\run_portal_poc.py --inspect
```

Esse modo abre o Playwright Inspector e cria somente um checklist de elementos a validar. Ele
não exporta HTML, tabela, cookies, tokens ou conteúdo fiscal. Consulte
[PORTAL_AUTOMATION_POC.md](PORTAL_AUTOMATION_POC.md).

## Testes

```powershell
.\venv\Scripts\python.exe -m pytest tests -q
```

A suíte cobre navegador visível, login manual, perfil/locks, destino, UNC, período, nomes,
validação XML/PDF, janela desktop e ausência estrutural da arquitetura removida.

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
