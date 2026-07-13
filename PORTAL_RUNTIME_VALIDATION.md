# Validação real do Portal Nacional da NFS-e

## Estado

**AGUARDANDO EXECUÇÃO ACOMPANHADA.**

Este documento não comprova login, consulta ou download enquanto os campos de evidência abaixo
não forem preenchidos durante a sessão real com o operador presente.

## Fase 1 — configuração e segurança

- Data da revisão: 13/07/2026
- URL inicial confirmada: `https://www.nfse.gov.br/EmissorNacional/Login`
- Navegador: Chromium visível
- Perfil: local, dedicado e ignorado
- Login/certificado/senha/CAPTCHA/MFA: exclusivamente manuais
- Consulta automática antes da inspeção: bloqueada
- Download antes da confirmação humana: bloqueado
- Download em lote: fora do escopo
- Configurações esperadas declaradas e sem aliases duplicados: aprovado
- `.env`, perfil, temporários e diagnósticos não versionados: aprovado
- Certificado/chave privada presente no workspace: nenhum encontrado
- Chaves locais de senha/certificado/token/autorização/cookie: ausentes
- Testes automatizados: `34 passed`
- `pip check`: aprovado
- Smoke da janela PySide6: aprovado, com consulta desabilitada
- Smoke de abertura/fechamento do Chromium: aprovado, sem navegação real

## Evidências da execução acompanhada

- Data e hora do teste: pendente
- Domínios observados, somente hostname: pendente
- Domínio autenticado: pendente
- Forma de acesso observada: pendente
- Fluxo de login observado: pendente
- Evidência exclusiva da área autenticada: pendente
- Tela de Notas Recebidas: pendente
- Limite de período observado: pendente
- Loading: pendente
- Estrutura sanitizada da tabela: pendente
- Paginação: pendente
- Fluxo XML: pendente
- Fluxo PDF: pendente
- Modais ou novas abas: pendente
- Erros e limitações: pendente

## Seletores confirmados

Nenhum. Os candidatos permanecem sem estratégia em `app/portal/selectors.py` até serem observados
no Inspector. Não registrar aqui nome de contribuinte, certificado, senha, cookie, token, XML
completo ou URL com parâmetro.

## Consulta controlada

- Período: pendente
- Tipo: Notas Recebidas
- Quantidade encontrada: pendente
- Integração à tabela desktop: pendente

## Download unitário

- Nota escolhida manualmente: pendente, sem dados pessoais neste relatório
- Pasta escolhida: pendente, registrar somente descrição sanitizada
- XML: pendente
- PDF: pendente
- Validação: pendente
- Resumo: pendente

## Riscos restantes

- domínios federais de autenticação ainda não foram observados;
- não há elementos reais confirmados para estado, filtro, tabela ou download;
- o portal pode abrir PDF em nova aba;
- CAPTCHA e expiração ainda precisam de evidência real;
- nenhuma ação fiscal deve ser automatizada enquanto este documento estiver pendente.
