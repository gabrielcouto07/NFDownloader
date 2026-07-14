# Primeira carga do catálogo

Na primeira execução para uma empresa e ambiente, a tela mostra que o catálogo está sendo preparado. A aplicação consome sequencialmente apenas o histórico disponibilizado pelo serviço oficial, salva cada resposta na inbox durável e interpreta os documentos.

Não há estimativa por data, busca binária ou promessa de quantidade fixa de meses. Ao terminar, a tela apresenta o intervalo realmente conhecido e o status da cobertura.

## Procedimento controlado

1. mantenha `ADN_ENVIRONMENT=homologacao`;
2. abra o aplicativo e verifique o certificado;
3. clique em **Atualizar catálogo**;
4. acompanhe lotes e documentos no progresso;
5. não abra uma segunda instância;
6. se cancelar, aguarde a persistência segura da resposta em andamento;
7. reabra e atualize: a inbox pendente será processada antes de nova chamada.

Se o serviço solicitar pausa, aguarde o horário informado. Não clique repetidamente.

O serviço pode encerrar a sequência com `NENHUM_DOCUMENTO_LOCALIZADO` e código `E2220`. O aplicativo trata essa combinação como fim normal da carga, não como erro e não altera o cursor nessa resposta vazia.

## Interpretação de cobertura

- **Período totalmente disponível**: carga inicial concluída, sequência íntegra e período dentro do intervalo conhecido;
- **Parte do período ainda não foi sincronizada**: resultado pode ser usado, mas a ausência de notas não é conclusiva;
- **Fora da cobertura**: o catálogo não alcança o período;
- **Cobertura desconhecida**: não há evidência suficiente para afirmar zero.

Depois de validar Homologação, faça uma execução mínima em Produção com autorização do responsável fiscal.
