# Build Windows

## Pré-requisitos

- Windows 10/11 x64;
- Python 3.11 x64;
- certificado ICP-Brasil instalado em `Certificados do Usuário Atual > Pessoal`, com chave privada;
- acesso HTTPS aos domínios oficiais NFS-e.

## Gerar

```powershell
.\install_desktop.bat
.\venv\Scripts\python.exe .\scripts\build_windows.py
```

Saída esperada:

```text
dist\FiscalDownloader\FiscalDownloader.exe
```

O formato é `onedir`: distribua a pasta `FiscalDownloader` inteira. O executável não depende do código-fonte, não inicia servidor, não contém navegador e não inclui certificado, senha ou chave privada. O PowerShell e o Windows Certificate Store são componentes do Windows usados apenas para enumerar metadados seguros; a conexão mTLS é feita por WinHTTP/Schannel.

## Validar

1. copie a pasta `dist\FiscalDownloader` para um diretório de teste;
2. abra `FiscalDownloader.exe`;
3. confirme que o certificado instalado aparece mascarado;
4. verifique que nenhum navegador é aberto;
5. use uma pasta local temporária e depois uma UNC autorizada;
6. execute primeiro em Homologação;
7. confirme o relatório e o cache em `%LOCALAPPDATA%\FiscalDownloader`.

O binário não é assinado nesta entrega. Em distribuição corporativa, assine o `.exe` e o instalador com o certificado de assinatura de código da organização e valide o hash do artefato.

## Artefato final

Como as versões acompanhadas permaneceram abertas durante as validações, o pacote final foi gerado separadamente em:

```text
dist-final\FiscalDownloader\FiscalDownloader.exe
```

SHA-256: `CEDBD3064BDD1A538E352D6E93F44E4B7A9A7D748F400E447F6C8F63A28DE5F2`.

O pacote veio de um checkout limpo do `HEAD` validado, aprovou 129 testes e permaneceu estável no smoke test, sem processos-filhos, navegador ou arquivos Chromium/Playwright.
