# Guia de bloqueio do certificado na NFS-e

Este guia explica o comportamento esperado para os usuarios do downloader.

## O que o certificado faz

O certificado A1 da empresa e usado para autenticar a consulta oficial na API nacional da NFS-e.
Na API de distribuicao dos contribuintes, a consulta e feita por NSU pelo endpoint oficial
`/contribuintes/DFe/{NSU}`.

A documentacao oficial informa que a API permite consultar documentos em que o contribuinte aparece
como emitente, tomador ou intermediario. Tambem informa que a consulta por NSU pode usar um
`cnpjConsulta` com o mesmo CNPJ raiz do certificado usado na conexao.

Fontes oficiais:

- https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual/manual-contribuintes-apis-adn-sistema-nacional-nfse.pdf
- https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/apis-prod-restrita-e-producao

## O que significa "bloqueado"

Quando a API oficial responde HTTP `429`, ela esta dizendo que houve limite temporario de consultas.
Isso nao significa que o certificado A1 foi revogado ou inutilizado. Significa que, naquele momento,
o servico oficial nao quer receber novas chamadas daquele fluxo.

No app, esse bloqueio e tratado como cooldown compartilhado por:

- CNPJ da empresa
- ambiente (`producao` ou `homologacao`)
- API oficial da NFS-e

Enquanto o cooldown estiver ativo, o app nao chama a API oficial de novo.

## Quanto tempo dura

O app respeita o cabecalho `Retry-After` quando a API oficial enviar esse valor.
Quando a API responde `429` sem informar `Retry-After`, o app usa o padrao conservador configurado em:

```env
NFSE_RATE_LIMIT_DEFAULT_SECONDS=900
```

Ou seja: por padrao, 900 segundos = 15 minutos.

O horario exato de liberacao aparece na tela e tambem fica registrado no log.

## Onde o app registra o bloqueio

O cooldown fica salvo em:

```text
data/nfse_runtime/state/rate_limit_<cnpj>_<ambiente>.json
```

O mesmo horario tambem e refletido no estado do app para que a tela desabilite novas tentativas.

## Regra de uso para nao bloquear todo dia

1. Rode o sistema em uma unica VM/maquina central.
2. Os usuarios devem acessar pelo navegador, nunca subir outro motor da API em outro PC.
3. Se aparecer "bloqueado ate HH:MM", ninguem deve tentar de novo antes desse horario.
4. Use periodos curtos. O limite operacional da tela e 30 dias, mas o normal deve ser uma semana ou menos.
5. Nao fique clicando varias vezes. Uma consulta ja cria lock; espere o retorno final.
6. Comece com `Recebidas + XML`. Use `PDF` junto somente quando necessario, porque cada PDF pode gerar chamada extra.
7. Nao use override manual de NSU em rotina normal.
8. Se precisar corrigir NSU, faca isso uma vez, com motivo claro, e confira o log depois.

## O que o app faz para proteger

- Mantem um lock local para impedir duas consultas simultaneas.
- Salva o cursor por CNPJ, tipo e ambiente.
- Usa `NFSE_SEARCH_MODE=cursor` por padrao para seguir o NSU ja conhecido.
- Evita sondagens amplas de NSU por padrao.
- Para quando a API diz que nao ha documentos no proximo NSU.
- Salva apenas documentos que batem com tipo, periodo e busca informados.
- Desativa PDF local inventado no download normal.

## Mensagem operacional para os usuarios

Quando aparecer bloqueio:

```text
A API oficial da NFS-e colocou a empresa em espera temporaria.
Nao tente baixar de novo antes do horario mostrado na tela.
O certificado continua valido; o sistema so esta respeitando o limite do servico oficial.
```

Quando a consulta terminar sem PDF:

```text
Os XMLs podem ter sido encontrados normalmente, mas o servico oficial de DANFSe nao retornou PDF.
Nesse caso o app nao cria PDF artificial. Ele deixa o XML salvo e registra o motivo no log.
```
