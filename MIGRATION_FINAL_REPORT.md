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
- checkout limpo do `HEAD`: 124 aprovados;
- worktree atual, incluindo testes locais preexistentes preservados: 145 aprovados;
- dependências: íntegras;
- certificado: um candidato vigente, com chave privada e cadeia válida;
- Swagger Homologação: HTTP 200 por certificado Windows;
- build: 254 arquivos, 152.213.918 bytes;
- executável: 5.627.026 bytes;
- SHA-256 do executável: `8B82100B88DBD3C1B2677C99B90C930B181B3CF2F6D9020628269ECA74ED05BF`;
- smoke: processo estável, zero processos-filhos e nenhum artefato Chromium/Playwright.

## Validações reais ainda abertas

Nenhuma chamada fiscal `/DFe` foi disparada automaticamente. Consequentemente, carga inicial real, cobertura obtida, XML real e PDF real permanecem “não testados” até o operador confirmar o certificado na interface. Essa restrição evita consumir o cursor ou autenticar externamente sem a ação objetiva solicitada no plano.

## PDF

O Swagger atual confirma `GET /danfse/{chaveAcesso}`. A SE/CGNFS-e anunciou a descontinuação da API de geração atual a partir de 15/07/2026. O provedor é opcional, valida o arquivo e informa indisponibilidade; não há fallback fabricado.

## Migração e rollback

As tabelas existentes de operações, itens e preferências foram preservadas. As migrações são aditivas; nenhuma tabela Playwright ou dado local foi apagado. O código POC permanece fora do ponto de entrada enquanto suas alterações locais não forem removidas sem validação real. A tag histórica continua sendo o rollback do desenho anterior.

## Limitações e riscos

- regra oficial de retenção/inatividade não publicada;
- comportamento real do primeiro lote ainda não observado;
- descontinuação iminente do DANFSe;
- A3 pode exigir middleware/PIN;
- UNC, assinatura de código e proteção corporativa exigem validação no ambiente fiscal.
