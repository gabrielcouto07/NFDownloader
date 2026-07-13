# Plano final de implementação

Data: 13/07/2026

Branch: `refactor/portal-automation`

## Baseline obrigatório

- Python 3.11.9.
- `pytest`: **75 passed in 2.48s**.
- `pip check`: **No broken requirements found**.
- Nenhum arquivo do produto foi alterado antes desses gates.

## Fluxo atual auditado

1. O desktop cria uma `QThread` persistente que é proprietária de toda a API síncrona do
   Playwright.
2. O Chromium visível usa um perfil local dedicado; login, certificado, senha, Gov.br, MFA e
   CAPTCHA permanecem manuais.
3. O Dashboard autenticado é detectado por rota e marcadores estruturais.
4. A consulta navega para Recebidas/Emitidas, preenche `#datainicio` e `#datafim`, clica em
   `Filtrar`, lê `table tbody tr` e tenta percorrer a paginação.
5. As notas retornadas são mostradas no desktop. Downloads, histórico operacional completo e
   build PyInstaller ainda não existem.

## Estrutura real já observada

Os inventários sanitizados de 13/07/2026 registram, na tela de Notas Recebidas:

- rota `/EmissorNacional/Notas/Recebidas`;
- uma tabela sem `id`, `role` ou `data-testid` estável;
- seis colunas por linha;
- cabeçalhos funcionais incluindo `Emitida por`, `Competência` e `Situação`;
- **15 linhas em `tbody`** e 16 elementos `tr` no total;
- sexta célula com seis links/ações na inspeção inicial;
- ação textual `Download XML`;
- paginação tradicional `.pagination`;
- controles de paginação renderizados como links para a própria rota, sem texto funcional
  suficiente no inventário sanitizado;
- nenhuma evidência atual de tabela virtualizada.

O log real da mesma implementação terminou com `páginas=1 total=1`, apesar das 15 linhas no DOM.

## Causa da divergência

A extração anterior lia todas as linhas candidatas, porém `_row_portal_id()` usava o primeiro atributo
não vazio entre `data-id`, `data-chave`, `href` e `id` de qualquer link da célula de ações. Os
links estruturais dessa tabela não expõem um caminho sanitizado estável no inventário e podem
repetir alvos de modal/JavaScript em todas as linhas. Esse valor é copiado para `portal_id` e
`portal_key`; `collect_all()` então o usa como chave exclusiva e elimina as demais linhas.

A comparação sanitizada no DOM real após a correção confirmou exatamente o mecanismo:

- linhas candidatas: 6;
- identificadores encontrados pelo algoritmo antigo: 6;
- atributo escolhido pelo algoritmo antigo: `href` nas 6 linhas;
- valores únicos pelo algoritmo antigo: **1**;
- identidades únicas pelo algoritmo novo: **6**;
- notas finais: **6**.

O defeito não está no parser de data de dois dígitos: esse formato já é aceito. Também não é falta
de linhas no DOM: a evidência real registra 15. A suíte anterior não detectava a falha porque sua
única fixture continha uma linha e um `href` artificialmente único.

A correção deve rejeitar atributos genéricos/repetidos como identidade, extrair identificadores
estáveis de parâmetros/atributos quando existirem e usar uma assinatura completa da linha como
fallback. A assinatura de paginação deve ser independente da identidade definitiva da nota.

## Seletores envolvidos

- navegação: `a[href="/EmissorNacional/Notas/Recebidas"]` e equivalente de Emitidas;
- datas: `#datainicio` e `#datafim`;
- filtro: botão acessível `Filtrar` / `button[type="submit"]` contextual;
- tabela: atualmente `table`/primeira tabela; será escolhida pelos cabeçalhos e estrutura;
- linhas: todos os `tbody tr` da tabela selecionada;
- loading: seletores estruturais conhecidos, sem depender exclusivamente deles;
- paginação: `.pagination` e controles `next`/rótulos/estado desabilitado;
- downloads: ainda precisam de validação acompanhada no DOM real antes de serem fixados.

## Sequência de implementação

1. Adicionar diagnóstico sanitizado de tabela e resultado, com contagens, descartes, assinaturas
   hash e paginação.
2. Implementar espera de estabilização por leituras consecutivas, recriando locators após
   redesenho.
3. Corrigir seleção da tabela, extração tolerante, identidade e deduplicação.
4. Tornar a paginação determinística, com mudança real de assinatura, limites e detecção de loop.
5. Confirmar no portal real igualdade entre contador visual, linhas DOM, linhas parseadas e notas
   únicas.
6. Validar no DOM real as ações normais de XML e PDF; só então implementar download unitário com
   `expect_download`/popup, temporário, validação, SHA-256 e movimento atômico.
7. Implementar XML + PDF, deduplicação de arquivos, quarentena e organização configurável.
8. Completar operação persistida, progresso por formato, cancelamento, pausa por CAPTCHA/sessão e
   relatório/CSV.
9. Expandir UI para `Consultar e Baixar`, validações e confirmação somente acima de 100 notas.
10. Revisar e validar PyInstaller em Windows.

## Arquivos previstos

- `app/portal/pages/base_notes_page.py`
- `app/portal/models.py`
- `app/portal/selectors.py`
- `app/portal/diagnostics.py`
- `app/portal/query_service.py`
- `app/desktop/controllers/portal_controller.py`
- `app/desktop/main_window.py`
- `app/desktop/widgets/*`
- `app/domain/*`
- `app/downloads/*`
- `app/persistence/*`
- `app/config.py`, `.env.example`, `requirements.txt`
- fixtures e testes correspondentes
- documentação e configuração de build

## Riscos e gates

- A tabela e os controles do portal podem mudar sem aviso; falhar de forma explícita e gerar
  diagnóstico sanitizado.
- Links de ação podem abrir modal, popup ou download direto; cada formato exige observação real.
- CAPTCHA e sessão expirada exigem ação humana e retomada idempotente.
- O perfil contém sessão sensível e nunca pode ser copiado para rede ou log.
- Caminhos UNC e build portátil exigem validação no ambiente fiscal.
- Após cada fase: executar a suíte completa e `pip check`; não avançar em caso de falha.
- Não declarar o aplicativo pronto antes dos testes reais A–F acompanhados pelo operador.

## Resultado da fase 1

- Espera por três snapshots consecutivos iguais implementada.
- Locators de tabela/linhas são recriados após cada redesenho/página.
- Tabela escolhida por estrutura/cabeçalhos, sem depender de `.first`.
- Campos inválidos ou ausentes geram warning e permanecem como `None`.
- Identificadores genéricos/repetidos são rejeitados; fallback usa assinatura completa hash.
- Paginação possui assinatura real, limite, detecção de loop e controle seguinte estrutural.
- Teste real de 13/07/2026: 6 visíveis, 6 interpretadas, 0 descartadas, 6 únicas.
- Suíte após a fase: 82 testes aprovados; `pip check` aprovado.

## Resultado da fase 2

- A estabilização passou a calcular contagens e SHA-256 das linhas em uma única avaliação do DOM;
  nenhum texto fiscal retorna ao log/diagnóstico.
- Paginação real tradicional confirmada em `.pagination`.
- Não há evidência de virtualização: todas as linhas de cada página estavam montadas e visíveis.
- Período real de 01/07/2026 a 13/07/2026: 5 páginas, respectivamente 15, 15, 15, 15 e
  2 linhas.
- Resultado acumulado: 62 linhas interpretadas, 62 assinaturas únicas, 62 notas finais, sem loop
  ou duplicação.
- O portal não expôs contador textual compatível; a igualdade foi conferida pela soma das linhas
  reais de todas as páginas.
- A leitura inicial ainda fazia muitas viagens Playwright por linha e levava cerca de 88 segundos,
  parecendo congelada logo após o filtro. A extração completa também foi convertida para uma única
  avaliação DOM por página.
- Reteste de desempenho: 63 notas (uma nova nota entrou entre as execuções), 5 páginas, progresso
  aproximadamente a cada 5 segundos e conclusão em 25,25 segundos.
- Emitidas também foi exercitado automaticamente: 56 notas, 4 páginas e 20,39 segundos antes da
  última otimização.
- A espera de estabilização retornada pelo filtro agora é reutilizada pela primeira página, e a
  espera retornada pela paginação é reutilizada pela página seguinte; não há mais espera duplicada.
- Quando há cabeçalhos, o parser não usa mais posições presumidas de Recebidas em Emitidas. Isso
  elimina falsos warnings de data e evita preencher uma coluna com dados de outra.
- Gate atualizado: 86 testes aprovados e `pip check` aprovado.
