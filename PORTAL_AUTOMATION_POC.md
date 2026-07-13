# POC de navegador e login manual do Portal Nacional da NFS-e

## Estado e limite desta etapa

Esta POC implementa exclusivamente:

- Playwright com Chromium ou Chrome em modo visivel;
- um unico contexto persistente por execucao;
- perfil local e dedicado, separado do perfil pessoal do operador;
- bloqueio contra duas execucoes simultaneas no mesmo perfil;
- abertura de uma URL HTTPS explicitamente configurada e limitada ao dominio `nfse.gov.br`;
- espera pela autenticacao inteiramente manual;
- confirmacao do operador e encerramento controlado.

Ela nao consulta notas, nao seleciona datas, nao descobre seletores, nao baixa arquivos, nao
interage com CAPTCHA/MFA/certificado e nao le cookies ou tokens. A configuracao antiga de
ADN/NSU continua intacta e o fluxo web atual nao chama esta POC.

Nesta etapa, o estado `authenticated` significa somente que o operador confirmou o login e a
pagina permaneceu em um dominio permitido. A deteccao automatica por elemento do portal sera
implementada apenas depois que os seletores reais forem observados e documentados.

## Preparacao

No PowerShell, dentro de `nfe_downloader`:

```powershell
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe -m playwright install chromium
```

O contexto persistente segue a API oficial `launch_persistent_context`. O Playwright tambem
recomenda um diretorio de perfil separado do perfil principal do Chrome:

- <https://playwright.dev/python/docs/api/class-browsertype#browser-type-launch-persistent-context>
- <https://playwright.dev/python/docs/browsers>

## Configuracao controlada

Copie para o `.env` somente as variaveis `PORTAL_*` necessarias, usando `.env.example` como
referencia. Antes de executar:

1. confirme manualmente, no navegador, qual e a URL operacional correta;
2. informe essa URL em `PORTAL_BASE_URL`, sem credenciais, query string ou fragmento;
3. mantenha `PORTAL_ALLOWED_HOSTS=nfse.gov.br`;
4. mantenha `PORTAL_HEADLESS=false` e `PORTAL_REQUIRE_MANUAL_LOGIN=true`;
5. use a pasta local dedicada `./data/browser_profile`;
6. ative `PORTAL_AUTOMATION_ENABLED=true` somente durante a POC.

Nao use o perfil pessoal do Chrome. A POC recusa uma pasta nao vazia que nao tenha sido criada
por ela e recusa caminho UNC ou unidade de rede para o perfil.

## Execucao acompanhada

```powershell
.\venv\Scripts\python.exe .\scripts\run_portal_poc.py
```

O navegador permanece visivel. O operador realiza login, selecao de certificado, senha,
CAPTCHA ou MFA diretamente no portal. O terminal exibe:

> Conclua a autenticação ou verificação no navegador e depois clique em Continuar.

Depois da confirmacao, a POC para sem navegar para consulta ou download. Com
`PORTAL_KEEP_BROWSER_OPEN=true`, uma segunda confirmacao encerra o navegador. `Ctrl+C` tambem
faz encerramento controlado.

## Criterios de aceite desta POC

- o Chromium abre visivelmente com o diretorio dedicado;
- uma segunda execucao no mesmo perfil e bloqueada;
- o operador consegue concluir manualmente os desafios apresentados pelo portal;
- a sessao persiste no perfil entre execucoes, conforme as regras do proprio portal;
- fechar o navegador antes da confirmacao produz erro claro;
- logs e mensagens nao exibem query string, cookies, tokens ou senhas;
- nenhum arquivo fiscal e consultado ou baixado.

## Proximo gate, ainda nao autorizado nesta etapa

Somente depois da validacao humana desta POC devem ser levantados os seletores reais. Depois
disso, o primeiro teste funcional sera restrito a um dia e uma unica nota conhecida, com
confirmacao humana antes do download. Esse gate nao faz parte do codigo atual.
