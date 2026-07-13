# Validação real do Portal Nacional da NFS-e

## Estado

**DASHBOARD E PRIMEIRA CONSULTA REAL OBSERVADOS; DOWNLOAD AINDA NÃO IMPLEMENTADO.**

A consulta foi executada em Notas Recebidas para um único dia. Nenhuma ação de download foi
executada.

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

O botão `Consultar notas` permanece liberado somente após a autenticação e envia os filtros ao
worker do portal. A leitura está limitada ao resultado estrutural observado e não inicia downloads.

## Reteste real pós-correção

- comando: `venv\\Scripts\\python.exe scripts\\run_desktop.py 2>&1 | Tee-Object -FilePath desktop_auth_test.log`;
- login manual com certificado: concluído;
- Dashboard real detectado em aproximadamente 16:41:51 BRT;
- status observado no log: `authenticated_dashboard`;
- marcadores estruturais encontrados: `Meus dados`, `Rascunhos` e o painel de últimas NFS-e;
- `authentication_detected` recebido pela MainWindow;
- filtros e `Consultar notas` habilitados;
- navegador permaneceu aberto: `True`;
- processo Python permaneceu ativo após a autenticação;
- PowerShell permaneceu disponível para acompanhamento;
- consulta e download: não executados.

O log persistente foi gravado em `logs/desktop_crash.log`; o log da sessão acompanhada foi
gravado em `desktop_auth_test.log`. Não houve traceback nem encerramento após o Dashboard.

## Testes automatizados

- fixtures HTML sanitizadas: login, Dashboard, Dashboard sem marcador, CAPTCHA e sessão expirada;
- resultado atual: `75 passed`;
- `pip check`: aprovado;
- portal real não é acessado pela suíte.

## Consulta acompanhada em 13/07/2026

- tela: `https://www.nfse.gov.br/EmissorNacional/Notas/Recebidas`;
- período informado: um único dia, sem registrar dados fiscais;
- campos confirmados: `#datainicio` e `#datafim`;
- botão confirmado: `Filtrar` (`button[type=submit]` com texto contextual);
- tabela observada: seis células por linha, com geração, emitente, competência, valor, situação e ações;
- resultado exibido no desktop: 1 linha retornada pela leitura atual;
- divergência observada: o navegador exibiu mais linhas na mesma tela durante a consulta, portanto a
  leitura/paginação ainda precisa de nova validação antes de ser considerada completa;
- download XML/PDF: não iniciado;
- navegador permaneceu visível e o desktop permaneceu responsivo.

## Pendências da validação real

- repetir a validação em outra sessão, se necessário;
- executar novamente o Inspector separadamente e clicar em `Resume`;
- confirmar a leitura de todas as linhas visíveis e a paginação em mais de um resultado;
- observar loading, paginação, XML e PDF em etapa posterior;
- implementar e validar download unitário somente depois da correção da divergência da tabela.

## Reteste real da contagem após a correção

Execução acompanhada em 13/07/2026, sem iniciar download:

- período: um dia;
- tabelas encontradas: 1;
- `tbody`: 1;
- linhas candidatas: 6;
- linhas visíveis: 6;
- linhas ocultas: 0;
- linhas interpretadas: 6;
- linhas descartadas: 0;
- assinaturas únicas: 6;
- notas finais: 6;
- páginas processadas: 1.

A causa foi confirmada por comparação sanitizada no DOM. O algoritmo anterior escolhia `href`
como identidade nas seis linhas, mas havia somente um valor único. A deduplicação transformava
assim seis notas em uma. A implementação nova rejeita a identidade repetida e usa os atributos
estáveis/assinatura completa de cada linha; foram obtidas seis identidades únicas. Nenhum valor de
`href`, dado fiscal, cookie ou token foi registrado.

A igualdade desse período foi comprovada. A paginação com mais de uma página e os downloads XML/PDF
continuam dependentes dos testes reais específicos antes da liberação do produto completo.

## Reteste real de múltiplas páginas

Execução acompanhada em 13/07/2026, sem iniciar download, para o período de 01/07/2026 a
13/07/2026:

- mecanismo observado: paginação tradicional `.pagination`;
- página 1: 15 linhas;
- página 2: 15 linhas;
- página 3: 15 linhas;
- página 4: 15 linhas;
- página 5: 2 linhas;
- total interpretado: 62;
- assinaturas únicas: 62;
- notas finais: 62;
- linhas ocultas: 0 em todas as páginas;
- descartes: 0;
- loop/duplicação: não observado.

Não foi observada tabela virtualizada nem carregamento por scroll. O portal não apresentou um
contador textual reconhecível; a conferência foi feita pela soma das linhas efetivamente montadas
em todas as páginas. A troca de página foi confirmada por mudança de assinatura SHA-256 e nova
estabilização do DOM.

### Reteste de desempenho após o relato de congelamento

O operador esclareceu que a aparente paralisação ocorria depois de `Filtrar`. A causa era a leitura
de cada célula/atributo por chamadas Playwright separadas. Embora a UI estivesse em outra thread,
o primeiro progresso demorava e a operação parecia congelada.

A tabela completa agora é lida em uma avaliação DOM por página, mantendo os valores somente em
memória e registrando apenas contagens/hashes. No reteste real subsequente:

- uma nova nota havia entrado no portal; o total passou legitimamente de 62 para 63;
- páginas: 15, 15, 15, 15 e 3 notas;
- progresso: aproximadamente a cada 5 segundos;
- tempo total após autenticação: 25,25 segundos;
- total final: 63 notas e 63 identidades únicas.

### Validação de Emitidas

A navegação e consulta automáticas de Emitidas foram exercitadas no período mensal, sem download:

- página 1: 15 notas;
- página 2: 15 notas;
- página 3: 15 notas;
- página 4: 11 notas;
- total: 56 notas;
- tempo observado: 20,39 segundos.

O teste revelou que os cabeçalhos de Emitidas não podem herdar posições presumidas de Recebidas.
As notas eram preservadas, mas a primeira coluna gerava warnings incorretos de data. O parser agora
só usa fallback posicional quando não há nenhum cabeçalho reconhecido. A estabilização retornada
pelo filtro/paginação também passou a ser reutilizada, removendo a segunda espera que causava a
sensação de congelamento após `Filtrar`.

## Limites preservados

- consulta implementada no worker, mas a contagem retornada ainda não é considerada definitiva;
- navegação assistida para Notas Recebidas/Emitidas;
- nenhum download XML/PDF;
- nenhum download em lote;
- nenhuma automação de certificado, senha, Gov.br, MFA ou CAPTCHA;
- nenhuma alteração de storage ou persistência fiscal.
