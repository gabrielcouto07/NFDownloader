# Solução de problemas

## Certificado não aparece

Confirme em `certmgr.msc` que ele está em Certificados do Usuário Atual > Pessoal, está vigente e possui chave privada. Certificado instalado apenas para outro usuário não aparece.

## Certificado recusado

Verifique validade, cadeia ICP-Brasil, uso “Autenticação do Cliente” e correspondência do CNPJ. Em A3, confirme token conectado, middleware e PIN quando o Windows solicitar.

## Serviço pediu uma pausa

Não tente novamente antes do horário exibido. A pausa fica persistida e bloqueia novas chamadas externas, mas consultas/exportações já existentes no catálogo continuam disponíveis.

## Cobertura parcial ou desconhecida

Execute **Atualizar catálogo** e aguarde o fim atual da distribuição. Se o período continuar fora da cobertura, a API oficial não disponibilizou evidência suficiente para confirmar ausência de notas.

## PDF indisponível

O endpoint oficial pode não possuir o documento e está em processo de descontinuação. Exporte o XML. O aplicativo não gera um PDF artificial apresentado como oficial.

## Arquivo já existe

Se o hash for idêntico, ele é marcado como já existente. Se o conteúdo for diferente, recebe sufixo de hash; nada é sobrescrito silenciosamente.

## Pasta de rede

Confirme que o compartilhamento está acessível com a mesma conta Windows e permite criar/remover um arquivo. Use o caminho UNC completo. A publicação usa temporário e rename atômico no destino.

## Diagnóstico

Relatórios ficam em `%LOCALAPPDATA%\FiscalDownloader\reports` e erros sanitizados em `logs`. Eles não contêm XML completo, certificado ou chave privada.
