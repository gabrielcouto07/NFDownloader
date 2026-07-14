# Certificado instalado no Windows

## Requisito

Instale o certificado empresarial ICP-Brasil em **Certificados do Usuário Atual > Pessoal > Certificados**. Ele deve estar vigente, possuir chave privada, cadeia confiável e uso de autenticação do cliente.

O aplicativo mostra apenas nome amigável, CNPJ mascarado, emissor, validade e status. A impressão digital é usada internamente para localizar o certificado selecionado.

## Segurança

- a chave privada permanece no provedor criptográfico do Windows;
- a conexão mTLS usa WinHTTP/Schannel;
- nenhum PFX, senha ou PEM é lido/criado;
- certificado integral, cookies e conteúdo fiscal não entram nos logs;
- o SQLite não armazena senha ou chave privada.

Certificados A3 podem solicitar PIN pela interface segura do token/middleware do fabricante. O aplicativo não captura esse PIN.

## Verificação

1. abra o aplicativo;
2. clique em **Selecionar certificado**;
3. confira o CNPJ mascarado e a validade;
4. clique em **Verificar**;
5. só prossiga quando o status indicar que o certificado está pronto.

Se nada aparecer, abra `certmgr.msc`, confira `Pessoal > Certificados` e confirme que a conta Windows atual possui acesso à chave privada.

## Validação realizada

Em 14/07/2026, um certificado instalado em `CurrentUser\My` foi listado, validado e usado por WinHTTP para ler o Swagger protegido de Homologação, com HTTP 200. Nenhuma chave foi exportada.
