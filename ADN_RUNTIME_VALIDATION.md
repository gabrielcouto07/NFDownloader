# Validação real controlada do ADN

Data: 14/07/2026

Ambiente: Homologação.

## Execução autorizada

O operador selecionou e verificou o certificado instalado no Windows. Foram executadas duas chamadas controladas ao endpoint de distribuição `/DFe`, sem retry e sem registrar CNPJ completo, chave de acesso ou XML em logs.

Resultado observado:

- HTTP 200;
- um lote salvo na inbox comprimida antes do avanço do cursor;
- cursor monotônico avançado;
- 10 itens recebidos: 9 NFS-e e 1 evento;
- a segunda chamada retornou `NENHUM_DOCUMENTO_LOCALIZADO` com o código terminal `E2220`;
- a carga inicial foi marcada como completa e contínua, sem avançar o cursor na resposta vazia.

## Correção orientada pela resposta real

O evento oficial recebido usa a raiz XML `evento`. O parser inicialmente não reconheceu esse envelope, isolou o item e manteve as outras 9 notas no catálogo. A correção passou a reconhecer a raiz oficial e a processar documentos-base antes dos eventos do mesmo lote.

A inbox durável foi então reprocessada localmente, sem nova chamada HTTP:

- 9 notas catalogadas;
- 1 evento de cancelamento aplicado;
- zero itens com falha;
- zero duplicações no catálogo.

## Exportação real

As 9 notas reais foram exportadas como XML para uma pasta temporária:

- 9 arquivos salvos;
- 9 arquivos XML válidos;
- zero falhas e zero indisponíveis;
- pasta temporária removida ao final da validação.

Uma única chamada ao serviço oficial DANFSe retornou HTTP 200. O PDF foi validado, armazenado no cache e exportado novamente junto com o XML correspondente, sem acesso externo adicional:

- 1 XML válido;
- 1 DANFSe/PDF válido;
- zero falhas e zero indisponíveis.

## Consultas por data

O botão **Consultar e Baixar** foi separado da sincronização. Filtros de datas consultam somente o SQLite local; novas chamadas de distribuição ocorrem exclusivamente pelo botão **Atualizar catálogo**. PDFs ainda ausentes podem ser obtidos individualmente pelo serviço DANFSe durante a exportação solicitada.

## Ainda pendente

- comprovar a cobertura do período escolhido pelo usuário;
- validar um destino UNC real;
- autorizar separadamente qualquer chamada em Produção.
