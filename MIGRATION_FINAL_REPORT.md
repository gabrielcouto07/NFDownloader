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
- checkout limpo do `HEAD`: 126 aprovados;
- worktree atual, incluindo testes locais preexistentes preservados: 147 aprovados;
- dependências: íntegras;
- certificado: um candidato vigente, com chave privada e cadeia válida;
- Swagger Homologação: HTTP 200 por certificado Windows;
- build corrigido: 254 arquivos, 152.209.073 bytes;
- executável corrigido: 5.622.181 bytes;
- SHA-256 do executável corrigido: `161F49B51F7E053EA6010CC277B3EC91E9C722E6F4BC86A2A6E9A906B03354C3`;
- smoke: processo estável, zero processos-filhos e nenhum artefato Chromium/Playwright.

## Validação fiscal real

Após confirmação objetiva do operador, foi executada exatamente uma chamada `/DFe` em Homologação. A resposta HTTP 200 foi persistida antes do cursor e trouxe 9 NFS-e e 1 evento. O evento real revelou a raiz XML `evento`; o parser foi corrigido e a inbox foi reprocessada sem nova chamada HTTP, terminando com 9 notas catalogadas, 1 cancelamento aplicado e zero falhas.

Uma exportação temporária confirmou 9 XMLs reais válidos, sem falhas. A carga inicial ainda não chegou ao fim da distribuição, portanto a cobertura do período continua parcial. PDF real e UNC continuam pendentes.

## PDF

O Swagger atual confirma `GET /danfse/{chaveAcesso}`. A SE/CGNFS-e anunciou a descontinuação da API de geração atual a partir de 15/07/2026. O provedor é opcional, valida o arquivo e informa indisponibilidade; não há fallback fabricado.

## Migração e rollback

As tabelas existentes de operações, itens e preferências foram preservadas. As migrações são aditivas; nenhuma tabela Playwright ou dado local foi apagado. O código POC permanece fora do ponto de entrada enquanto suas alterações locais não forem removidas sem validação real. A tag histórica continua sendo o rollback do desenho anterior.

## Limitações e riscos

- regra oficial de retenção/inatividade não publicada;
- carga inicial real ainda não concluída até o fim da distribuição;
- descontinuação iminente do DANFSe;
- A3 pode exigir middleware/PIN;
- UNC, assinatura de código e proteção corporativa exigem validação no ambiente fiscal.
