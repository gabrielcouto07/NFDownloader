# Validação real controlada do ADN

Data: 14/07/2026

Ambiente: Homologação.

## Execução autorizada

O operador selecionou e verificou o certificado instalado no Windows. Foi executada exatamente uma chamada fiscal ao endpoint de distribuição `/DFe`, sem retry e sem registrar CNPJ completo, chave de acesso ou XML em logs.

Resultado observado:

- HTTP 200;
- um lote salvo na inbox comprimida antes do avanço do cursor;
- cursor monotônico avançado;
- 10 itens recebidos: 9 NFS-e e 1 evento;
- carga inicial ainda não concluída, pois o fim da distribuição não foi alcançado nessa chamada.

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

## Ainda pendente

- continuar a carga em Homologação até a resposta sem documentos;
- comprovar a cobertura do período escolhido pelo usuário;
- executar uma consulta controlada de PDF oficial, caso o endpoint permaneça disponível;
- validar um destino UNC real;
- autorizar separadamente qualquer chamada em Produção.
