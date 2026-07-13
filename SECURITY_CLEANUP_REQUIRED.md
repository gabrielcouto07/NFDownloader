# Limpeza de segurança necessária

Data da auditoria: 13/07/2026

Branch: `refactor/portal-automation`

Rollback confirmado: `pre-portal-refactor-20260713`

## Método seguro

A auditoria examinou nomes de arquivos, nomes de variáveis e presença de padrões sensíveis.
Valores do `.env`, senhas, tokens, cookies e conteúdo de certificados não foram impressos nem
copiados para este relatório.

## Achados atuais

| Local | Achado | Ação |
|---|---|---|
| `.env` local e ignorado | A chave de identificação empresarial está presente. As chaves de senha, arquivo de certificado e token da API antiga não estão presentes. | Manter fora do Git. Remover a chave empresarial local quando o operador confirmar que não precisa mais dela. |
| `.env.example` anterior | Continha placeholders de certificado/senha, identificação empresarial, API antiga e caminhos internos de exemplo. | Substituído por configuração exclusivamente desktop/portal, sem credenciais. |
| Código ativo antigo | O suporte a leitura de certificado, cliente remoto, servidor e serviços legados foi removido no commit de ruptura arquitetural. | Coberto por teste estrutural para impedir retorno. |
| Testes antigos | Os testes exclusivos de certificado, API, worker e servidor foram removidos; validações XML/PDF foram reescritas sem cliente remoto. | Manter a nova suíte estrutural ativa. |
| Documentação antiga | Tutorial, guia técnico, manual PDF e README antigo foram removidos ou substituídos. | Manter somente documentos de migração e desktop. |
| Workspace atual | Nenhum arquivo `.pfx`, `.p12`, `.pem` ou `.key` está presente fisicamente fora dos ambientes virtuais. | Não restaurar certificado no diretório do projeto. |
| Git do repositório interno | Apenas `.env.example` aparece; não foi encontrado `.env` real nem arquivo de certificado versionado nesse repositório. | Manter as barreiras e não reescrever automaticamente. |
| Git do repositório pai `DownloaderNF` | `MEDICAL.pfx` ainda é rastreado e aparece deletado no worktree. O histórico por nome também contém `MEDICAL.pfx` e `MEDICAL 2.pfx`. O conteúdo não foi aberto. | Tratar como exposição potencial, validar revogação/substituição e limpar o histórico do repositório pai de forma coordenada. |

O CNPJ é dado empresarial potencialmente sensível, mas não é senha. O valor local não foi lido
por esta auditoria. O novo aplicativo não precisa dessa configuração para autenticar no portal.

## Risco do histórico

A ausência física do certificado não elimina as cópias do Git pai. Os nomes de dois arquivos PFX
foram confirmados no histórico do repositório externo. Além disso, identificadores da configuração
antiga aparecem em revisões de `.env.example`, `README.md` e `Tutorial pro código.txt`. Antes de
tornar qualquer um dos repositórios público, recomenda-se executar um scanner de segredos e
revisar os commits sem registrar valores em tickets ou logs.

Um arquivo com extensão de certificado foi commitido no repositório pai. Removê-lo do worktree
mais novo não elimina as cópias anteriores. Portanto:

1. revogue ou substitua imediatamente o certificado;
2. troque a senha associada;
3. suspenda a distribuição de clones e artefatos antigos;
4. reescreva o histórico em uma cópia de segurança;
5. force a atualização dos remotos e peça novo clone a todos os colaboradores.

## Comandos sugeridos, não executados

Use `git-filter-repo` no repositório pai somente depois de coordenar a reescrita com todos os
usuários:

```powershell
# Remover certificados que tenham existido em qualquer caminho do histórico
git filter-repo --path-glob '*.pfx' --path-glob '*.p12' --path-glob '*.pem' --path-glob '*.key' --invert-paths --force

# Substituir valores textuais confirmados. O arquivo deve ficar fora do repositório.
git filter-repo --replace-text C:\caminho-seguro\replacements.txt --force
```

O arquivo `replacements.txt` deve conter os valores reais a substituir e nunca deve ser
commitido. Depois da reescrita, valide todos os refs, faça novo scan e publique somente com a
aprovação do responsável pelo repositório.

## Por que um PFX exposto é crítico

Um PFX pode reunir certificado e chave privada. Com a senha comprometida, terceiros podem se
autenticar como a empresa, acessar documentos fiscais e produzir trilhas de auditoria atribuídas
ao titular. Apenas apagar o arquivo local não revoga a credencial nem remove clones, caches,
backups, artefatos de CI ou commits antigos.

## Barreiras permanentes

- `.env`, variações locais, certificados, chaves, bancos, logs, perfis e downloads temporários
  permanecem ignorados;
- a aplicação desktop não terá campo de senha nem caminho de certificado;
- o Playwright não lê PFX, chave privada, senha, cookies ou tokens;
- mensagens e relatórios não incluem dados de sessão;
- o histórico Git não será alterado sem confirmação explícita.
