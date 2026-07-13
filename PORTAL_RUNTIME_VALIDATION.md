# Validação real do Portal Nacional da NFS-e

## Estado

**DASHBOARD OBSERVADO; CORREÇÃO AUTOMATIZADA PRONTA PARA REVALIDAÇÃO NO DESKTOP.**

Esta etapa não comprova consulta nem download. Nenhuma ação fiscal foi executada.

## Execução acompanhada de 13/07/2026

- horário técnico do início da inspeção: aproximadamente 16:16 BRT;
- URL inicial: `https://www.nfse.gov.br/EmissorNacional/Login`;
- login observado: certificado selecionado e autenticado integralmente pelo operador;
- redirecionamento autenticado: `https://www.nfse.gov.br/EmissorNacional/Dashboard`;
- domínio observado: `www.nfse.gov.br`;
- domínio autenticado: `www.nfse.gov.br`;
- tela exibida: Dashboard do Portal do Contribuinte;
- consulta iniciada: não;
- navegação automática para Notas Recebidas: não;
- download iniciado: não.

O primeiro teste revelou duas esperas explícitas: `page.pause()` no modo Inspector, que exige
`Resume`, e `input()` no script após a retomada. Também revelou que o detector conservador nunca
produzia o estado autenticado e que o desktop não fazia polling da página. A correção removeu os
`input()` do fluxo, manteve `page.pause()` somente sob `--inspect` com mensagem clara, adicionou
detecção estrutural e polling por `QTimer` na thread do Playwright.

## Evidência autenticada confirmada

A autenticação exige, em conjunto:

- hostname explicitamente permitido;
- rota `/EmissorNacional/Dashboard`, tolerando query string e barra final;
- ausência de rota/controle de login;
- ausência de CAPTCHA e mensagem de sessão expirada;
- ao menos um marcador estrutural exclusivo visível.

Marcadores observados e registrados em `app/portal/selectors.py`:

- `PORTAL CONTRIBUINTE` — `get_by_text(..., exact=True)` — obrigatório;
- `Meus dados` — `get_by_text(..., exact=True)` — obrigatório;
- `Rascunhos` — `get_by_text(..., exact=True)` — opcional;
- `Últimas NFS-e emitidas nos últimos 30 dias` — `get_by_text(..., exact=True)` — opcional.

Validação dos marcadores: 13/07/2026. Nenhum nome, documento fiscal, certificado, cookie, token
ou parâmetro de URL foi registrado.

## Comportamento corrigido

- o modo normal nunca abre o Inspector e não aguarda entrada de console;
- o modo Inspector explica a pausa e reavalia a página imediatamente após `Resume`;
- o desktop consulta o estado a cada 750 ms, com timeout padrão de 300 s;
- o polling para em autenticação, expiração, fechamento, cancelamento ou timeout;
- Dashboard válido emite autenticação uma única vez;
- o status muda para `Autenticado` e libera tipo de nota, datas e `Consultar notas`;
- Playwright e polling permanecem fora da thread principal do PySide6;
- logs contêm horário, estado, URL sanitizada e nomes funcionais dos marcadores.

O botão `Consultar notas` está liberado para validar o estado visual solicitado, mas ainda não
executa consulta nesta correção restrita.

## Testes automatizados

- fixtures HTML sanitizadas: login, Dashboard, Dashboard sem marcador, CAPTCHA e sessão expirada;
- resultado atual: `55 passed`;
- `pip check`: aprovado;
- portal real não é acessado pela suíte.

## Pendências da validação real

- executar o desktop normal após esta correção;
- confirmar que o mesmo Dashboard real é detectado em poucos segundos;
- confirmar visualmente filtros e botão `Consultar notas` habilitados;
- executar novamente o Inspector separadamente e clicar em `Resume`;
- navegar manualmente até Notas Recebidas em etapa posterior;
- observar seletores reais de datas, filtro, loading, tabela, paginação, XML e PDF.

## Limites preservados

- nenhuma consulta implementada;
- nenhuma navegação automática para Notas Recebidas;
- nenhum download XML/PDF;
- nenhum download em lote;
- nenhuma automação de certificado, senha, Gov.br, MFA ou CAPTCHA;
- nenhuma alteração de storage ou persistência fiscal.
