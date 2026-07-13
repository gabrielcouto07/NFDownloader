# Relatório da primeira entrega desktop

Data: 13/07/2026

Branch: `refactor/portal-automation`

## Resultado

O ponto de entrada principal agora é uma aplicação PySide6. Nenhum servidor é iniciado. A janela
abre e fecha o navegador através de uma thread dedicada, mantém login manual, permite escolher
uma pasta gravável e deixa consulta/download desabilitados até a descoberta real dos elementos
do portal.

## Removido

- clientes de distribuição e legado fiscal;
- leitura de PFX, extração de chave e configuração de senha/certificado;
- serviços de sincronização, estado incremental, recuperação e polling;
- worker e locks da operação antiga;
- modelos, schemas e banco de estado antigos;
- aplicação FastAPI, routers, templates e static;
- start Uvicorn para Windows/Linux e script de validação obsoleto;
- reset da estrutura fixa de armazenamento;
- documentação e manual técnico antigos;
- testes exclusivos dos componentes removidos;
- caches, logs, bancos gerados, estados antigos e ambiente virtual externo duplicado.

A relação arquivo a arquivo está em `PROJECT_CLEANUP_PLAN.md`. O conteúdo removido permanece
recuperável pela tag de rollback, não como código morto no produto.

## Criado

- `app/desktop`: aplicação, janela, controlador e widgets;
- `app/portal`: navegador, sessão, estado, perfil, Inspector e registro central de elementos;
- `app/downloads`: destino, validação XML/PDF, nomes e quarentena;
- `app/domain`: filtros, nota, operação e estados;
- `app/persistence`: banco local e preferências sem credenciais;
- `scripts/run_desktop.py` e novos scripts `.bat`;
- testes separados em `tests/desktop`, `tests/portal` e `tests/downloads`;
- teste estrutural contra o retorno da arquitetura removida.

## Validação realizada

- baseline antes da remoção: `116 passed`;
- gate da remoção: `18 passed`;
- gate inicial do desktop: `22 passed`;
- suíte final ampliada: `30 passed`;
- smoke da janela real em plataforma Qt offscreen: aprovado;
- Chromium/Playwright já instalados e smoke de contexto persistente aprovado na etapa anterior;
- tag `pre-portal-refactor-20260713`: confirmada.

## Limites e riscos

- URL operacional ainda precisa de confirmação humana;
- estado autenticado ainda depende da confirmação do operador;
- Inspector ainda não registrou elementos reais;
- nenhum fluxo de consulta, paginação ou download foi implementado;
- certificado e seleção do Windows precisam de teste acompanhado no computador fiscal;
- pasta UNC precisa de teste de escrita no compartilhamento real;
- build PyInstaller fica para a etapa de empacotamento;
- o `.env` local ainda contém uma identificação empresarial antiga e ignorada; o operador pode
  removê-la quando confirmar que nenhum uso externo depende dela.
- o repositório Git pai ainda contém nomes de dois arquivos PFX no histórico; o arquivo atual está
  deletado do worktree, mas revogação/substituição e `git-filter-repo` continuam necessários sob
  coordenação do responsável.

## Próxima etapa

Executar, com operador autorizado:

```powershell
.\venv\Scripts\python.exe .\scripts\run_portal_poc.py --inspect
```

Confirmar URL, login, seleção de certificado e tela de notas recebidas. Registrar somente
elementos estáveis em `app/portal/selectors.py`. A consulta de um único dia só deve começar após
essa validação e deve permanecer separada de qualquer download real.
