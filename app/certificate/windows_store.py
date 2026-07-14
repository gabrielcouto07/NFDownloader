"""Windows Certificate Store enumeration and Schannel/WinHTTP transport.

Only public metadata and a certificate thumbprint cross the Python boundary. The
private key remains owned by its Windows cryptographic provider.
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import subprocess
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Mapping
from urllib.parse import urlsplit

from app.certificate.models import CertificateInfo


_LIST_CERTIFICATES_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$items = @(
  Get-ChildItem -Path Cert:\CurrentUser\My | ForEach-Object {
    $certificate = $_
    $cnpjMatch = [regex]::Match($certificate.Subject, '(?<![0-9A-Za-z])[0-9A-Za-z]{14}(?![0-9A-Za-z])')
    $friendly = $certificate.FriendlyName
    if ([string]::IsNullOrWhiteSpace($friendly)) {
      $friendly = $certificate.GetNameInfo([System.Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $false)
    }
    $issuer = $certificate.GetNameInfo([System.Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $true)
    $ekus = @($certificate.EnhancedKeyUsageList | ForEach-Object { $_.Value })
    [PSCustomObject]@{
      thumbprint = ($certificate.Thumbprint -replace '[^0-9A-Fa-f]', '').ToUpperInvariant()
      friendly_name = $friendly
      cnpj = $(if ($cnpjMatch.Success) { $cnpjMatch.Value } else { $null })
      issuer = $issuer
      valid_from = $certificate.NotBefore.ToUniversalTime().ToString('o')
      valid_to = $certificate.NotAfter.ToUniversalTime().ToString('o')
      has_private_key = [bool]$certificate.HasPrivateKey
      enhanced_key_usages = $ekus
      trusted = [bool]$certificate.Verify()
    }
  }
)
ConvertTo-Json -InputObject $items -Depth 4 -Compress
"""


def _run_powershell(script: str, *, timeout_seconds: int = 30) -> str:
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    startupinfo = None
    creationflags = 0
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        creationflags = subprocess.CREATE_NO_WINDOW
    completed = subprocess.run(
        [
            "powershell.exe",
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-EncodedCommand",
            encoded,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_seconds,
        check=False,
        startupinfo=startupinfo,
        creationflags=creationflags,
    )
    if completed.returncode != 0:
        raise RuntimeError("Não foi possível consultar o Windows Certificate Store.")
    return completed.stdout.lstrip("\ufeff").strip()


def _parse_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


class WindowsCertificateProvider:
    def list_certificates(self) -> tuple[CertificateInfo, ...]:
        if os.name != "nt":
            return ()
        output = _run_powershell(_LIST_CERTIFICATES_SCRIPT)
        if not output:
            return ()
        raw = json.loads(output)
        entries = raw if isinstance(raw, list) else [raw]
        certificates: list[CertificateInfo] = []
        for item in entries:
            if not isinstance(item, dict):
                continue
            certificates.append(
                CertificateInfo(
                    thumbprint=re.sub(r"[^0-9A-F]", "", str(item.get("thumbprint", "")).upper()),
                    friendly_name=str(item.get("friendly_name") or "Certificado sem nome amigável"),
                    cnpj=str(item["cnpj"]) if item.get("cnpj") else None,
                    issuer=str(item.get("issuer") or "Emissor não identificado"),
                    valid_from=_parse_datetime(str(item["valid_from"])),
                    valid_to=_parse_datetime(str(item["valid_to"])),
                    has_private_key=bool(item.get("has_private_key")),
                    enhanced_key_usages=tuple(
                        str(value) for value in (item.get("enhanced_key_usages") or []) if value
                    ),
                    trusted=bool(item.get("trusted")),
                )
            )
        return tuple(certificates)

    def get_certificate(self, thumbprint: str) -> CertificateInfo | None:
        normalized = re.sub(r"[^0-9A-F]", "", thumbprint.upper())
        return next(
            (item for item in self.list_certificates() if item.thumbprint == normalized),
            None,
        )


class FakeCertificateProvider:
    def __init__(self, certificates: tuple[CertificateInfo, ...] = ()):
        self.certificates = certificates

    def list_certificates(self) -> tuple[CertificateInfo, ...]:
        return self.certificates

    def get_certificate(self, thumbprint: str) -> CertificateInfo | None:
        normalized = re.sub(r"[^0-9A-F]", "", thumbprint.upper())
        return next((item for item in self.certificates if item.thumbprint == normalized), None)


@dataclass(frozen=True)
class CertificateHttpResponse:
    status_code: int
    headers: Mapping[str, str]
    body: bytes


class WindowsTransportError(RuntimeError):
    def __init__(self, message: str, *, code: int | None = None):
        self.code = code
        super().__init__(message)


class _CRYPT_HASH_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


class _CERT_CONTEXT(ctypes.Structure):
    _fields_ = [
        ("dwCertEncodingType", wintypes.DWORD),
        ("pbCertEncoded", ctypes.POINTER(ctypes.c_ubyte)),
        ("cbCertEncoded", wintypes.DWORD),
        ("pCertInfo", ctypes.c_void_p),
        ("hCertStore", ctypes.c_void_p),
    ]


class WindowsCertificateHttpTransport:
    """Minimal GET transport backed by WinHTTP and the selected store context."""

    WINHTTP_FLAG_SECURE = 0x00800000
    WINHTTP_OPTION_CLIENT_CERT_CONTEXT = 47
    WINHTTP_QUERY_STATUS_CODE = 19
    WINHTTP_QUERY_RAW_HEADERS_CRLF = 22
    WINHTTP_QUERY_FLAG_NUMBER = 0x20000000
    CERT_FIND_HASH = 0x00010000
    ENCODING = 0x00000001 | 0x00010000
    ERROR_WINHTTP_TIMEOUT = 12002

    def __init__(self, thumbprint: str, *, user_agent: str = "FiscalDownloader/1.0"):
        self.thumbprint = re.sub(r"[^0-9A-F]", "", thumbprint.upper())
        if len(self.thumbprint) != 40:
            raise ValueError("A impressão digital do certificado é inválida.")
        self.user_agent = user_agent

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        timeout_seconds: int = 30,
    ) -> CertificateHttpResponse:
        if os.name != "nt":
            raise WindowsTransportError("O transporte de certificado requer Windows.")
        parsed = urlsplit(url)
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            raise ValueError("A requisição mTLS exige uma URL HTTPS válida.")
        return self._request_windows(
            host=parsed.hostname,
            port=parsed.port or 443,
            target=(parsed.path or "/") + (f"?{parsed.query}" if parsed.query else ""),
            headers=headers or {},
            timeout_seconds=timeout_seconds,
        )

    def _request_windows(
        self,
        *,
        host: str,
        port: int,
        target: str,
        headers: Mapping[str, str],
        timeout_seconds: int,
    ) -> CertificateHttpResponse:
        winhttp = ctypes.WinDLL("winhttp", use_last_error=True)
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        winhttp.WinHttpOpen.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
        ]
        winhttp.WinHttpOpen.restype = ctypes.c_void_p
        winhttp.WinHttpSetTimeouts.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        winhttp.WinHttpSetTimeouts.restype = wintypes.BOOL
        winhttp.WinHttpConnect.argtypes = [
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            wintypes.WORD,
            wintypes.DWORD,
        ]
        winhttp.WinHttpConnect.restype = ctypes.c_void_p
        winhttp.WinHttpOpenRequest.argtypes = [
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        winhttp.WinHttpOpenRequest.restype = ctypes.c_void_p
        winhttp.WinHttpSetOption.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        winhttp.WinHttpSetOption.restype = wintypes.BOOL
        winhttp.WinHttpAddRequestHeaders.argtypes = [
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
        ]
        winhttp.WinHttpAddRequestHeaders.restype = wintypes.BOOL
        winhttp.WinHttpSendRequest.argtypes = [
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_size_t,
        ]
        winhttp.WinHttpSendRequest.restype = wintypes.BOOL
        winhttp.WinHttpReceiveResponse.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        winhttp.WinHttpReceiveResponse.restype = wintypes.BOOL
        winhttp.WinHttpQueryHeaders.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.LPCWSTR,
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
        ]
        winhttp.WinHttpQueryHeaders.restype = wintypes.BOOL
        winhttp.WinHttpQueryDataAvailable.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.DWORD),
        ]
        winhttp.WinHttpQueryDataAvailable.restype = wintypes.BOOL
        winhttp.WinHttpReadData.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        winhttp.WinHttpReadData.restype = wintypes.BOOL
        winhttp.WinHttpCloseHandle.argtypes = [ctypes.c_void_p]
        winhttp.WinHttpCloseHandle.restype = wintypes.BOOL
        crypt32.CertOpenSystemStoreW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        crypt32.CertOpenSystemStoreW.restype = ctypes.c_void_p
        crypt32.CertFindCertificateInStore.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.POINTER(_CERT_CONTEXT),
        ]
        crypt32.CertFindCertificateInStore.restype = ctypes.POINTER(_CERT_CONTEXT)
        crypt32.CertFreeCertificateContext.argtypes = [ctypes.POINTER(_CERT_CONTEXT)]
        crypt32.CertFreeCertificateContext.restype = wintypes.BOOL
        crypt32.CertCloseStore.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        crypt32.CertCloseStore.restype = wintypes.BOOL

        session = connection = request = store = None
        context = None
        try:
            session = winhttp.WinHttpOpen(self.user_agent, 0, None, None, 0)
            self._ensure_handle(session, "iniciar WinHTTP")
            milliseconds = max(1, int(timeout_seconds * 1000))
            if not winhttp.WinHttpSetTimeouts(session, milliseconds, milliseconds, milliseconds, milliseconds):
                self._raise_last_error("configurar timeout")
            connection = winhttp.WinHttpConnect(session, host, port, 0)
            self._ensure_handle(connection, "conectar ao serviço oficial")
            request = winhttp.WinHttpOpenRequest(
                connection,
                "GET",
                target,
                None,
                None,
                None,
                self.WINHTTP_FLAG_SECURE,
            )
            self._ensure_handle(request, "preparar a requisição")

            store = crypt32.CertOpenSystemStoreW(None, "MY")
            self._ensure_handle(store, "abrir o Windows Certificate Store")
            thumb_bytes = bytes.fromhex(self.thumbprint)
            thumb_buffer = (ctypes.c_ubyte * len(thumb_bytes)).from_buffer_copy(thumb_bytes)
            blob = _CRYPT_HASH_BLOB(
                len(thumb_bytes),
                ctypes.cast(thumb_buffer, ctypes.POINTER(ctypes.c_ubyte)),
            )
            context = crypt32.CertFindCertificateInStore(
                store,
                self.ENCODING,
                0,
                self.CERT_FIND_HASH,
                ctypes.byref(blob),
                None,
            )
            if not context:
                raise WindowsTransportError("O certificado selecionado não foi encontrado no Windows.")
            if not winhttp.WinHttpSetOption(
                request,
                self.WINHTTP_OPTION_CLIENT_CERT_CONTEXT,
                ctypes.byref(context.contents),
                ctypes.sizeof(_CERT_CONTEXT),
            ):
                self._raise_last_error("associar o certificado à conexão")

            header_text = "\r\n".join(f"{key}: {value}" for key, value in headers.items())
            if header_text and not winhttp.WinHttpAddRequestHeaders(
                request, header_text, len(header_text), 0x20000000
            ):
                self._raise_last_error("adicionar cabeçalhos")
            if not winhttp.WinHttpSendRequest(request, None, 0, None, 0, 0, 0):
                self._raise_last_error("enviar a requisição")
            if not winhttp.WinHttpReceiveResponse(request, None):
                self._raise_last_error("receber a resposta")

            status = wintypes.DWORD()
            status_size = wintypes.DWORD(ctypes.sizeof(status))
            if not winhttp.WinHttpQueryHeaders(
                request,
                self.WINHTTP_QUERY_STATUS_CODE | self.WINHTTP_QUERY_FLAG_NUMBER,
                None,
                ctypes.byref(status),
                ctypes.byref(status_size),
                None,
            ):
                self._raise_last_error("ler o status HTTP")
            response_headers = self._read_headers(winhttp, request)
            body = self._read_body(winhttp, request)
            return CertificateHttpResponse(int(status.value), response_headers, body)
        finally:
            if context:
                crypt32.CertFreeCertificateContext(context)
            if store:
                crypt32.CertCloseStore(store, 0)
            for handle in (request, connection, session):
                if handle:
                    winhttp.WinHttpCloseHandle(handle)

    def _read_headers(self, winhttp, request) -> dict[str, str]:
        size = wintypes.DWORD(0)
        winhttp.WinHttpQueryHeaders(
            request,
            self.WINHTTP_QUERY_RAW_HEADERS_CRLF,
            None,
            None,
            ctypes.byref(size),
            None,
        )
        if not size.value:
            return {}
        buffer = ctypes.create_unicode_buffer(size.value // ctypes.sizeof(ctypes.c_wchar))
        if not winhttp.WinHttpQueryHeaders(
            request,
            self.WINHTTP_QUERY_RAW_HEADERS_CRLF,
            None,
            buffer,
            ctypes.byref(size),
            None,
        ):
            self._raise_last_error("ler cabeçalhos")
        result: dict[str, str] = {}
        for line in buffer.value.split("\r\n")[1:]:
            if ":" in line:
                key, value = line.split(":", 1)
                result[key.strip().lower()] = value.strip()
        return result

    def _read_body(self, winhttp, request) -> bytes:
        chunks: list[bytes] = []
        while True:
            available = wintypes.DWORD()
            if not winhttp.WinHttpQueryDataAvailable(request, ctypes.byref(available)):
                self._raise_last_error("consultar dados da resposta")
            if available.value == 0:
                break
            buffer = ctypes.create_string_buffer(available.value)
            read = wintypes.DWORD()
            if not winhttp.WinHttpReadData(
                request, buffer, available.value, ctypes.byref(read)
            ):
                self._raise_last_error("ler a resposta")
            chunks.append(buffer.raw[: read.value])
        return b"".join(chunks)

    @staticmethod
    def _ensure_handle(handle, operation: str) -> None:
        if not handle:
            WindowsCertificateHttpTransport._raise_last_error(operation)

    @staticmethod
    def _raise_last_error(operation: str) -> None:
        code = ctypes.get_last_error()
        if code == WindowsCertificateHttpTransport.ERROR_WINHTTP_TIMEOUT:
            raise TimeoutError("Tempo limite ao acessar o serviço oficial.")
        raise WindowsTransportError(
            f"Falha do Windows ao {operation} (código {code}).",
            code=code,
        )
