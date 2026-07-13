# POC acompanhada do Portal Nacional da NFS-e

## Escopo

A POC abre um navegador visível com perfil persistente local e aguarda o usuário realizar toda
a autenticação. Ela não consulta notas, não preenche datas e não inicia downloads.

O aplicativo nunca interage com senha, arquivo de certificado, CAPTCHA, MFA, cookies ou tokens.
A seleção do certificado e todas as verificações pertencem ao fluxo normal do navegador.

## Preparação

```powershell
.\install_desktop.bat
Copy-Item .env.example .env
```

A URL operacional confirmada é
`https://www.nfse.gov.br/EmissorNacional/Login`. A automação desktop está habilitada no exemplo,
o navegador permanece visível e o perfil padrão é `data/browser_profile/`, local e ignorado pelo
Git.

## Execução normal

```powershell
.\venv\Scripts\python.exe .\scripts\run_portal_poc.py
```

Fluxo:

1. abre a URL HTTPS validada;
2. aguarda login, certificado e verificações manuais;
3. reavalia a página a cada 750 ms e reconhece o Dashboard por evidência estrutural;
4. encerra sem consulta ou download.

O aplicativo usa `Autenticado` somente ao combinar domínio oficial, rota exata do Dashboard,
ausência de login/CAPTCHA/sessão expirada e ao menos um marcador exclusivo confirmado. O modo
normal não abre o Inspector e não usa `input()` para controlar o fluxo.

## Modo Inspector

```powershell
.\venv\Scripts\python.exe .\scripts\run_portal_poc.py --inspect
```

O modo exibe `Execução pausada pelo Playwright Inspector. Clique em Resume para continuar.` e
pausa no Playwright Inspector. O operador navega manualmente e clica em `Resume`; o script então
reavalia a página atual, informa o estado detectado e continua o inventário sem outra espera.

O script gera em `data/portal_diagnostics/` um checklist contendo somente nomes e propósitos dos
elementos ainda não confirmados. Não coleta DOM, HTML, valores da tabela, cookies ou dados de
sessão.

Alvos do próximo acompanhamento:

- tela autenticada;
- recebidas e emitidas;
- datas inicial e final;
- filtro, loading, tabela e resultado vazio;
- linha, menu, XML, PDF e paginação;
- verificação humana e sessão expirada.

Os marcadores confirmados do Dashboard estão centralizados em `app/portal/selectors.py`. Os
elementos de Notas Recebidas, filtro, tabela e download continuam pendentes de observação real.

## Critérios de segurança

- navegador sempre visível;
- perfil dedicado e nunca em rede;
- uma execução por perfil;
- domínio HTTPS permitido;
- nenhuma credencial armazenada;
- nenhum conteúdo da página em diagnóstico;
- limpeza de sessão apenas após confirmação na interface;
- nenhuma consulta ou download antes da próxima autorização.
