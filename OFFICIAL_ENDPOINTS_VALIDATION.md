# Validação dos endpoints oficiais

Data: 14/07/2026

Fontes: somente Portal NFS-e/Gov.br e Swagger oficial protegido por certificado.

## Fontes oficiais

- [Manual dos Contribuintes — APIs do ADN](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual/manual-contribuintes-apis-adn-sistema-nacional-nfse.pdf), versão 1.0 de 12/02/2026.
- [Relação oficial de APIs de produção restrita e produção](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/apis-prod-restrita-e-producao).
- Swagger ADN Contribuinte de produção restrita, obtido em `https://adn.producaorestrita.nfse.gov.br/contribuintes/swagger/v1/swagger.json` por mTLS.
- Swagger DANFSe de produção restrita, obtido em `https://adn.producaorestrita.nfse.gov.br/danfse/swagger/v1/swagger.json` por mTLS.
- [Prorrogação da descontinuação da API DANFSe](https://www.gov.br/nfse/pt-br/noticias/se-cgnfs-e-prorroga-o-prazo-para-adequacao-ao-novo-leiaute-do-danfse), publicada em 30/06/2026.

## Ambientes

| Serviço | Produção restrita | Produção |
|---|---|---|
| ADN Contribuinte | `https://adn.producaorestrita.nfse.gov.br/contribuintes` | `https://adn.nfse.gov.br/contribuintes` |
| DANFSe legado | `https://adn.producaorestrita.nfse.gov.br/danfse` | `https://adn.nfse.gov.br/danfse` |

Todos exigem TLS 1.2 ou superior, autenticação mútua e certificado ICP-Brasil A1/A3 de CNPJ com autenticação de cliente.

## GET /DFe/{NSU}

- método: GET;
- path `NSU`: inteiro `int64`, obrigatório;
- query `cnpjConsulta`: string opcional; o manual informa que deve possuir o mesmo CNPJ raiz do certificado;
- query `lote`: booleano, padrão `true`;
- respostas documentadas: 200, 400 e 404, todas usando `LoteDistribuicaoNSUResponse`;
- acesso ao Swagger: testado com certificado Windows, HTTP 200;
- chamada fiscal: ainda não testada, aguardando confirmação objetiva do operador.

`StatusProcessamento` admite `REJEICAO`, `NENHUM_DOCUMENTO_LOCALIZADO` e `DOCUMENTOS_LOCALIZADOS`. `LoteDFe` contém itens com `NSU`, `ChaveAcesso`, `TipoDocumento`, `TipoEvento`, `ArquivoXml` e `DataHoraGeracao`. Tipos documentados: `NENHUM`, `DPS`, `PEDIDO_REGISTRO_EVENTO`, `NFSE`, `EVENTO`, `CNC`.

Não há `UltimoNSU`, `MaxNSU` ou equivalente no contrato publicado em 14/07/2026. Nenhuma regra de retenção ou de inatividade é especificada no manual de três páginas nem no Swagger; o aplicativo não importará regras da distribuição de NF-e estadual.

## GET /NFSe/{ChaveAcesso}/Eventos

- método: GET;
- chave no path, obrigatória;
- retorna lote de eventos vinculados;
- respostas documentadas: 200 e 404;
- Swagger testado; endpoint funcional não testado para evitar chamada fiscal adicional.

## GET /danfse/{chaveAcesso}

- método: GET;
- chave no path, obrigatória;
- respostas documentadas: 200, 400, 404 e 500;
- o Swagger não publica schema/content-type da resposta;
- Swagger testado; documento real ainda não testado;
- risco crítico: a API atual de geração do DANFSe está anunciada para descontinuação a partir de **15/07/2026**. Por isso o resultado é sempre opcional e validado como PDF antes do cache.

## Erros e limites

O cliente trata 401/403 como autenticação/certificado, 429 como rate limit, 5xx como indisponibilidade, timeout separadamente e rejeições no payload pelos campos `Erros`/`Alertas`. Não existe retry automático de 429. `Retry-After`, quando presente, define `blocked_until`; sem ele, usa-se pausa conservadora configurada e visível.

Nenhum limite quantitativo, janela de retenção ou regra de inatividade foi encontrado nas fontes vigentes. Esses pontos permanecem “não publicados/não confirmados”, em vez de receber valores presumidos.
