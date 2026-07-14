# Arquitetura final ADN

Data da auditoria: 14/07/2026

Branch: `refactor/portal-automation`

## Baseline

- Python 3.11.9.
- `pytest -q`: 107 testes aprovados e 1 falha preexistente causada pela remoção local de `.env.example`.
- `pip check`: nenhuma dependência quebrada.
- Worktree já continha alterações não commitadas na automação Playwright e relatórios removidos; elas foram preservadas durante a auditoria.
- A última alteração do portal ficou coberta pela suíte: não houve falha adicional além de `.env.example` ausente.

## Decisão

O fluxo operacional será `PySide6 -> Windows Certificate Store -> API ADN -> inbox durável -> parser -> SQLite -> cache -> exportação`. Atualização, consulta por data e exportação são serviços distintos. A consulta por período é exclusivamente local.

O NSU é um cursor técnico interno único por CNPJ e ambiente. Ele nunca é calculado a partir de data, nunca é separado por recebidas/emitidas e nunca aparece na interface.

## Componentes atuais reutilizados

- PySide6, bootstrap de instância única e tratamento sanitizado de exceções.
- Validação XML com `lxml` e PDF com `pypdf`.
- validação de destino local/UNC;
- nomenclatura Windows-safe, SHA-256, colisão, quarentena e publicação atômica;
- SQLite de preferências, operações e itens, preservado por migrações aditivas;
- filtros, atalhos de data e progresso/cancelamento como conceitos de interface.

## Componentes Playwright fora do fluxo normal

- `app/portal`, o controlador Playwright, o navegador persistente e os botões de portal não serão importados pelo novo ponto de entrada.
- A POC permanece temporariamente recuperável para comparação até a primeira validação real ADN completa; não é dependência operacional nem entra no build final.
- Após a chamada, lote, catálogo, XML e desktop reais serem validados, o código POC poderá ser movido para `legacy`/removido em mudança separada, sem perder alterações locais do operador.

## Certificado Windows

`CertificateStoreService` lista metadados seguros de `CurrentUser\\My`, valida vigência, chave privada, EKU de autenticação de cliente, CNPJ e cadeia. A conexão usa o contexto do certificado no Windows e Schannel/WinHTTP; não lê PFX, não solicita senha, não cria PEM e não exporta a chave privada.

Implementações:

- `CertificateProvider`: abstração;
- `WindowsCertificateProvider`: Windows Certificate Store;
- `FakeCertificateProvider`: testes;
- `WindowsCertificateHttpTransport`: requisições mTLS pelo contexto instalado.

## Endpoints confirmados

- produção restrita: `https://adn.producaorestrita.nfse.gov.br/contribuintes`;
- produção: `https://adn.nfse.gov.br/contribuintes`;
- `GET /DFe/{NSU}`, query opcional `cnpjConsulta`, query `lote` com padrão `true`;
- `GET /NFSe/{ChaveAcesso}/Eventos`;
- DANFSe legado: `GET https://adn[.producaorestrita].nfse.gov.br/danfse/{chaveAcesso}`.

O Swagger protegido foi lido em produção restrita com certificado instalado no Windows, sem PFX. A chamada fiscal `/DFe` ainda não foi executada nesta auditoria.

## Formato real documentado

`LoteDistribuicaoNSUResponse` contém `StatusProcessamento`, `LoteDFe`, `Alertas`, `Erros`, `TipoAmbiente`, `VersaoAplicativo` e `DataHoraProcessamento`. Cada item contém `NSU`, `ChaveAcesso`, `TipoDocumento`, `TipoEvento`, `ArquivoXml` e `DataHoraGeracao`.

O Swagger vigente não contém `UltimoNSU`, `MaxNSU` ou campo equivalente. O próximo pedido será o maior NSU de item confirmado mais um. Resposta vazia encerra o ciclo atual e não faz o cursor avançar artificialmente.

## Cursor e inbox

`adn_cursor` é único por CNPJ/ambiente, monotônico e protegido por lease local. `blocked_until` impede chamadas durante rate limit. Não há reset na UI.

Cada resposta integral é comprimida e gravada atomicamente em cache interno, registrada em `adn_inbox_batch` e confirmada antes do avanço do cursor. No reinício, lotes `received`, `processing` ou `failed` são retomados antes de nova chamada. Itens inválidos ou não suportados são registrados individualmente e não descartam o lote.

## Catálogo e cobertura

`nfse_document` guarda metadados, hashes e caminhos de cache. A deduplicação prioriza chave, identificador oficial, SHA-256 e por último NSU/tipo. A direção é classificada somente após parsing do XML.

`catalog_coverage` combina sequência de lotes, conclusão da carga inicial, datas documentais e última sincronização. Um zero só será apresentado como conclusivo quando a cobertura do período for confirmada; caso contrário a UI exibirá cobertura parcial/desconhecida.

## XML e PDF

`ArquivoXml` é decodificado de base64 e descompactado (GZip/ZIP quando aplicável), validado, hasheado e analisado por local-name com limites. Eventos de cancelamento atualizam a nota referenciada.

PDF é opcional. O endpoint DANFSe vigente foi confirmado no Swagger, porém a SE/CGNFS-e anunciou sua descontinuação a partir de 15/07/2026. O provedor valida `%PDF` e páginas antes do cache; HTML, erro, ausência e descontinuação não invalidam o XML nem a operação.

## Migrações

Migrações SQLite aditivas e versionadas preservam `operations`, `operation_items` e `settings`, criando `adn_cursor`, `adn_inbox_batch`, `adn_inbox_item`, `nfse_document`, `catalog_coverage` e `export_history`. Nenhuma tabela ou dado existente é apagado automaticamente.

## Riscos

- regra oficial de retenção/inatividade não está publicada no manual/Swagger vigente e não será presumida;
- o ponto inicial só será confirmado pela primeira chamada controlada; não haverá hint, busca binária ou NSU máximo artificial;
- o DANFSe legado está em descontinuação iminente;
- certificados A3 podem exigir interação do middleware/token;
- a primeira carga e o build precisam de teste acompanhado no computador fiscal.

## Ordem de implementação

1. documentação e certificado;
2. cliente de uma chamada sem retry;
3. cursor, inbox e retomada;
4. parser, classificação, catálogo e cobertura;
5. atualização incremental e consulta local;
6. PDF opcional e exportação atômica;
7. desktop sem navegador;
8. testes reais controlados;
9. build e documentação final.
