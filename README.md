# Fiscal Downloader

Aplicativo desktop Windows para manter um catálogo local de NFS-e pela API oficial do Ambiente de Dados Nacional e exportar XML/PDF por período.

## Fluxo

1. abra `FiscalDownloader.exe`;
2. selecione e verifique o certificado instalado no Windows;
3. escolha Recebidas ou Emitidas, período, XML/PDF e canceladas;
4. escolha a pasta de destino;
5. clique em **Consultar e Baixar**.

O aplicativo atualiza o catálogo, consulta o SQLite local e exporta os arquivos. Não abre navegador, não exibe CAPTCHA, não inicia servidor e não solicita PFX ou senha.

## Estado validado

- Windows Certificate Store enumerado com metadados mascarados;
- mTLS WinHTTP/Schannel validado contra o Swagger oficial protegido, HTTP 200;
- cliente oficial `/DFe/{NSU}` implementado sem retry automático;
- cursor interno único, inbox durável, retomada, lock e rate limit persistido;
- XML GZip/base64, parser de layouts, classificação e catálogo SQLite;
- cobertura conservadora e filtro local por data;
- PDF oficial opcional, validado antes do cache;
- exportação local/UNC, atômica, idempotente e organizada;
- desktop responsivo com progresso/cancelamento;
- 126 testes automatizados aprovados em checkout limpo;
- build corrigido `dist-validated/FiscalDownloader/FiscalDownloader.exe` gerado a partir de checkout limpo e iniciado em smoke test sem processo de navegador.

Uma chamada fiscal real ao `/DFe` em Homologação foi validada: HTTP 200, inbox persistida, cursor avançado, 9 NFS-e e 1 evento processados, além da exportação temporária de 9 XMLs válidos. Ainda faltam concluir a carga até o fim da distribuição, testar PDF real e validar um compartilhamento UNC. O endpoint DANFSe existente está oficialmente anunciado para descontinuação a partir de 15/07/2026; ausência de PDF nunca impede o XML.

## Instalação para desenvolvimento

```powershell
cd C:\caminho\para\nfe_downloader
.\install_desktop.bat
.\run_desktop.bat
```

Não é necessário instalar Chromium.

## Build

```powershell
.\venv\Scripts\python.exe .\scripts\build_windows.py
```

Distribua a pasta `dist\FiscalDownloader` inteira. Consulte [BUILD_WINDOWS.md](BUILD_WINDOWS.md).

## Dados locais

Por padrão:

```text
%LOCALAPPDATA%\FiscalDownloader\
  fiscal_downloader.db
  catalog\
  reports\
  logs\
```

O cache técnico não é a pasta escolhida pelo usuário. Exportações podem ser repetidas sem apagar ou mover o cache.

## Configuração

`.env` é opcional e ignorado pelo Git. Copie `.env.example` apenas para trocar ambiente, timeout ou caminhos locais. Não coloque certificado, senha, chave privada, token ou CNPJ no arquivo.

O padrão é Homologação. Troque para Produção somente depois de concluir o checklist real.

## Testes

```powershell
.\venv\Scripts\python.exe -m pytest -q
.\venv\Scripts\python.exe -m pip check
```

## Documentação

- [Arquitetura final](FINAL_ADN_ARCHITECTURE.md)
- [Endpoints oficiais](OFFICIAL_ENDPOINTS_VALIDATION.md)
- [Validação real controlada](ADN_RUNTIME_VALIDATION.md)
- [Certificado Windows](CERTIFICATE_STORE_GUIDE.md)
- [Primeira carga](FIRST_CATALOG_LOAD_GUIDE.md)
- [Guia do usuário](USER_GUIDE.md)
- [Solução de problemas](TROUBLESHOOTING.md)
- [Checklist de release](RELEASE_CHECKLIST.md)
- [Relatório de migração](MIGRATION_FINAL_REPORT.md)
