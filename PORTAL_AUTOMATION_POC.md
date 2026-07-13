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
3. recebe uma confirmação explícita do operador;
4. encerra sem consulta ou download.

Até a validação acompanhada, a confirmação humana mantém o estado `Autenticação em andamento`.
O aplicativo só usará `Autenticado` depois de combinar URL compatível, ausência de login/CAPTCHA
e elementos exclusivos confirmados da área interna. Nenhum seletor definitivo foi inventado.

## Modo Inspector

```powershell
.\venv\Scripts\python.exe .\scripts\run_portal_poc.py --inspect
```

O modo pausa no Playwright Inspector. O operador deve chegar manualmente à tela de notas e
observar preferencialmente roles, labels, textos funcionais e atributos estáveis.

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

Depois da observação, cada elemento confirmado será centralizado em `app/portal/selectors.py`
com propósito, estratégia principal, fallback seguro e data de validação.

## Critérios de segurança

- navegador sempre visível;
- perfil dedicado e nunca em rede;
- uma execução por perfil;
- domínio HTTPS permitido;
- nenhuma credencial armazenada;
- nenhum conteúdo da página em diagnóstico;
- limpeza de sessão apenas após confirmação na interface;
- nenhuma consulta ou download antes da próxima autorização.
