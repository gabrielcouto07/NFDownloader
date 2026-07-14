# Checklist de release

Data: 14/07/2026

## Automatizado/concluído

- [x] 129 testes aprovados em checkout limpo.
- [x] `pip check` sem dependências quebradas.
- [x] certificado Windows listado e validado sem exportar chave.
- [x] Swagger protegido acessado por WinHTTP/Schannel, HTTP 200.
- [x] endpoints e schemas oficiais registrados.
- [x] cursor único, monotônico, com lock e bloqueio persistido.
- [x] inbox confirmada antes do cursor e retomada testada.
- [x] parsing GZip/base64, layouts, eventos e item defeituoso isolado.
- [x] recebidas e emitidas derivadas de um mesmo lote.
- [x] catálogo, índices, deduplicação e consulta local por data.
- [x] cobertura completa/parcial/desconhecida testada.
- [x] PDF válido, HTML rejeitado e ausência sem perda do XML.
- [x] exportação XML/PDF, colisão, existente, cancelada e atomicidade.
- [x] desktop sem botões de portal, responsivo e cancelável.
- [x] `dist-final/FiscalDownloader/FiscalDownloader.exe` gerado de checkout limpo.
- [x] smoke do executável sem Chromium/processo de navegador.

## Acompanhado — obrigatório antes de produção

- [x] operador verifica o certificado correto na UI.
- [x] uma única chamada `/DFe` em Homologação, sem retry.
- [x] resposta real persistida na inbox e cursor confirmado.
- [x] inbox terminal real recuperada sem repetição da chamada.
- [x] XML real parseado e classificação conferida.
- [ ] período conhecido comparado com os XMLs catalogados.
- [x] exportação XML real para pasta temporária.
- [x] PDF real registrado como disponível, validado e armazenado em cache.
- [x] execução repetida sem lote/arquivo duplicado.
- [ ] pasta UNC real validada.
- [ ] chamada mínima em Produção autorizada.
- [ ] binário assinado e aprovado pelo endpoint protection corporativo.

Não liberar Produção enquanto qualquer item acompanhado obrigatório permanecer aberto.
