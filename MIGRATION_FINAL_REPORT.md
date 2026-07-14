# Relatório final de migração

Data: 14/07/2026

Branch: `refactor/portal-automation`

## Resultado implementado

O ponto de entrada desktop usa certificado instalado no Windows e a API oficial ADN. O fluxo normal não importa Playwright, não abre navegador e não contém CAPTCHA. Atualização, consulta SQLite e exportação são responsabilidades separadas.

Foram adicionados cliente tipado ADN, WinHTTP/Schannel, cursor único, inbox comprimida, migrações, parser, classificação, catálogo, cobertura, PDF opcional, exportação atômica, controller Qt e interface final.

## Causa dos problemas antigos

A arquitetura anterior tratava o identificador sequencial como aproximação temporal. Busca binária, offsets, hints anuais, cursores por direção e múltiplas tentativas misturavam sincronização com pesquisa por data, ampliando chamadas e risco de bloqueio. A automação seguinte corrigiu a interface e paginação, mas o portal exige hCaptcha por documento, tornando-o inadequado para download operacional.

A solução atual usa o identificador sequencial somente para consumir o próximo lote e usa datas exclusivamente no catálogo local.

## Validações

- baseline: 107 aprovados e 1 falha por `.env.example` removido;
- checkout limpo do `HEAD`: 129 aprovados;
- worktree atual, incluindo testes locais preexistentes preservados: 150 aprovados;
- dependências: íntegras;
- certificado: um candidato vigente, com chave privada e cadeia válida;
- Swagger Homologação: HTTP 200 por certificado Windows;
- build final: 254 arquivos, 152.210.285 bytes;
- executável final: 5.623.393 bytes;
- SHA-256 do executável final: `CEDBD3064BDD1A538E352D6E93F44E4B7A9A7D748F400E447F6C8F63A28DE5F2`;
- smoke: processo estável, zero processos-filhos e nenhum artefato Chromium/Playwright.

## Validação fiscal real

Após confirmação objetiva do operador, a primeira chamada `/DFe` em Homologação retornou HTTP 200, foi persistida antes do cursor e trouxe 9 NFS-e e 1 evento. O evento real revelou a raiz XML `evento`; o parser foi corrigido e a inbox foi reprocessada sem nova chamada HTTP, terminando com 9 notas catalogadas, 1 cancelamento aplicado e zero falhas.

A segunda chamada `/DFe` retornou o estado terminal `NENHUM_DOCUMENTO_LOCALIZADO` com `E2220`. O tratamento foi corrigido para reconhecer esse contrato real como fim normal, sem avanço artificial do cursor. A carga inicial ficou completa e contínua, sem lotes pendentes.

Uma chamada DANFSe retornou HTTP 200 e PDF válido. A exportação temporária confirmou os 9 XMLs reais e, para a nota do teste, XML e DANFSe válidos exportados juntos. UNC continua pendente.

## PDF

O Swagger atual confirma `GET /danfse/{chaveAcesso}`. A SE/CGNFS-e anunciou a descontinuação da API de geração atual a partir de 15/07/2026. O provedor é opcional, valida o arquivo e informa indisponibilidade; não há fallback fabricado.

## Migração e rollback

As tabelas existentes de operações, itens e preferências foram preservadas. As migrações são aditivas; nenhuma tabela Playwright ou dado local foi apagado. O código POC permanece fora do ponto de entrada enquanto suas alterações locais não forem removidas sem validação real. A tag histórica continua sendo o rollback do desenho anterior.

## Limitações e riscos

- regra oficial de retenção/inatividade não publicada;
- descontinuação iminente do DANFSe;
- A3 pode exigir middleware/PIN;
- UNC, assinatura de código e proteção corporativa exigem validação no ambiente fiscal.
