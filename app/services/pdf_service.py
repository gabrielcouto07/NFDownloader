"""PDF helpers for official download, validation and visual DANFSe fallback generation."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader
from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from app.clients.nfse_client import NfseClient, NfseRateLimitError, NfseRemoteDocument
from app.config import settings
from app.services.nfse_parser import NfseXmlParser, ParsedNfseXml
from app.utils import db_now, logger


MIN_PDF_BYTES = 1500
MIN_GENERATED_PDF_BYTES = 500
REQUIRED_TEXT_MARKERS = ("DANFSe", "Prestador", "Tomador")
PUBLIC_QUERY_URL = "https://www.nfse.gov.br/consultapublica"


@dataclass
class PdfValidationResult:
    """Validation result for a PDF payload or file."""

    valid: bool
    reason: str | None = None
    page_count: int = 0
    extracted_text: str = ""
    size_bytes: int = 0

    @property
    def text_length(self) -> int:
        return len(self.extracted_text or "")


@dataclass
class PdfResolution:
    """Describe the resolved PDF payload for a document."""

    content: bytes | None
    used_fallback: bool = False
    warning: str | None = None
    source: str = "none"
    strategy_code: str = "NONE"
    strategy_label: str = "SEM_PDF"


class PdfService:
    """Resolve official PDF content or generate a robust local fallback."""

    def __init__(self) -> None:
        self.parser = NfseXmlParser()

    async def resolve_pdf(self, client: NfseClient, document: NfseRemoteDocument) -> PdfResolution:
        """Return a valid PDF, preferring embedded content and using local generation as the stable path."""
        if document.pdf_content:
            validation = validate_pdf_bytes(document.pdf_content)
            if validation.valid:
                logger.info("PDF embutido aceito. nsu=%s tamanho=%s", document.nsu, validation.size_bytes)
                return PdfResolution(
                    content=document.pdf_content,
                    used_fallback=False,
                    source="embedded",
                    strategy_code="A",
                    strategy_label="A_API_OFICIAL",
                )
            logger.warning("PDF embutido rejeitado. nsu=%s motivo=%s", document.nsu, validation.reason)

        danfse_api_deprecated = settings.is_nfse_danfse_api_deprecated()
        if document.access_key and not danfse_api_deprecated:
            try:
                official_pdf = await client.download_pdf_by_access_key(document.access_key)
            except NfseRateLimitError:
                raise
            except Exception as exc:
                official_pdf = None
                logger.warning("Falha ao baixar PDF oficial. chave=%s erro=%s", document.access_key, exc)

            if official_pdf:
                validation = validate_pdf_bytes(official_pdf)
                if validation.valid:
                    logger.info(
                        "PDF oficial aceito. chave=%s paginas=%s texto=%s",
                        document.access_key,
                        validation.page_count,
                        validation.text_length,
                    )
                    return PdfResolution(
                        content=official_pdf,
                        used_fallback=False,
                        source="official_api",
                        strategy_code="A",
                        strategy_label="A_API_OFICIAL",
                    )
                logger.warning(
                    "PDF oficial rejeitado. chave=%s motivo=%s tamanho=%s",
                    document.access_key,
                    validation.reason,
                    validation.size_bytes,
                )

            public_portal_loader = getattr(client, "download_public_portal_pdf_by_access_key", None)
            try:
                public_pdf = await public_portal_loader(document.access_key) if callable(public_portal_loader) else None
            except Exception as exc:
                public_pdf = None
                logger.warning("Falha ao baixar PDF do portal publico. chave=%s erro=%s", document.access_key, exc)

            if public_pdf:
                validation = validate_pdf_bytes(public_pdf)
                if validation.valid:
                    logger.info(
                        "PDF do portal publico aceito. chave=%s paginas=%s texto=%s",
                        document.access_key,
                        validation.page_count,
                        validation.text_length,
                    )
                    return PdfResolution(
                        content=public_pdf,
                        used_fallback=False,
                        source="public_portal",
                        strategy_code="B",
                        strategy_label="B_PORTAL_PUBLICO",
                    )
                logger.warning(
                    "PDF do portal publico rejeitado. chave=%s motivo=%s tamanho=%s",
                    document.access_key,
                    validation.reason,
                    validation.size_bytes,
                )
        elif danfse_api_deprecated:
            logger.info(
                "DANFSe legado ignorado para NSU=%s. PDF local sera usado somente se o fallback estiver habilitado.",
                document.nsu,
            )

        if not settings.nfse_enable_pdf_fallback:
            warning = (
                f"PDF oficial nao disponivel para a NFS-e {document.number}. "
                "O PDF local a partir do XML esta desabilitado, entao nenhum PDF foi salvo."
            )
            logger.warning("%s NSU=%s", warning, document.nsu)
            return PdfResolution(content=None, used_fallback=False, source="none", warning=warning)

        xml_content = document.xml_content
        if not xml_content and document.access_key:
            xml_content = await client.download_xml_by_access_key(document.access_key)
            document.xml_content = xml_content

        if not xml_content:
            logger.warning("PDF unavailable for NSU=%s. No file will be created.", document.nsu)
            return PdfResolution(content=None, used_fallback=False, source="none")

        try:
            fallback = self.build_fallback_pdf_for_document(document, xml_content=xml_content)
        except Exception as exc:
            logger.warning("Falha ao gerar PDF local. nsu=%s erro=%s", document.nsu, exc)
            logger.warning("PDF unavailable for NSU=%s. No file will be created.", document.nsu)
            return PdfResolution(content=None, used_fallback=False, source="none")
        validation = validate_pdf_bytes(fallback)
        if not validation.valid:
            logger.warning(
                "PDF fallback gerado invalido para NSU=%s. motivo=%s",
                document.nsu,
                validation.reason,
            )
            logger.warning("PDF unavailable for NSU=%s. No file will be created.", document.nsu)
            return PdfResolution(content=None, used_fallback=False, source="none")

        logger.info(
            "PDF local gerado e validado. nsu=%s paginas=%s texto=%s modo_primario=%s",
            document.nsu,
            validation.page_count,
            validation.text_length,
            danfse_api_deprecated,
        )
        return PdfResolution(
            content=fallback,
            used_fallback=not danfse_api_deprecated,
            warning=(
                None
                if danfse_api_deprecated
                else (
                    f"PDF oficial nao disponivel para a NFS-e {document.number}. "
                    "Foi gerado um DANFSe visual local a partir do XML oficial."
                )
            ),
            source="local_generation",
            strategy_code="C",
            strategy_label="C_GERACAO_LOCAL",
        )

    def build_fallback_pdf_for_document(self, document: NfseRemoteDocument, *, xml_content: str | None = None) -> bytes:
        """Build a local DANFSe representation using parsed XML first and document metadata as complement."""
        parsed = ParsedNfseXml()
        if xml_content:
            try:
                parsed = self.parser.parse(xml_content)
            except Exception as exc:
                logger.warning("Falha ao interpretar XML para PDF fallback. nsu=%s erro=%s", document.nsu, exc)

        parsed.numero_nfse = parsed.numero_nfse or document.number
        parsed.codigo_verificacao = parsed.codigo_verificacao or document.access_key
        parsed.data_emissao = parsed.data_emissao or document.issue_date
        parsed.competencia = parsed.competencia or document.competence
        parsed.cnpj_prestador = parsed.cnpj_prestador or document.issuer_cnpj
        parsed.nome_prestador = parsed.nome_prestador or document.issuer_name
        parsed.cnpj_tomador = parsed.cnpj_tomador or document.recipient_cnpj
        parsed.nome_tomador = parsed.nome_tomador or document.recipient_name
        parsed.cnpj_intermediario = parsed.cnpj_intermediario or document.intermediary_cnpj
        parsed.nome_intermediario = parsed.nome_intermediario or document.intermediary_name
        parsed.valor_servico = parsed.valor_servico or document.service_value
        parsed.municipio = parsed.municipio or document.city
        parsed.municipio_prestacao = parsed.municipio_prestacao or document.city
        parsed.xml_path = document.xml_file_path or parsed.xml_path
        parsed.qr_code_url = parsed.qr_code_url or PUBLIC_QUERY_URL
        return build_fallback_pdf(data=parsed, nsu=str(document.nsu or "") or None)


def build_fallback_pdf(*, data: ParsedNfseXml, nsu: str | None = None) -> bytes:
    """Generate a visible, structured DANFSe-style PDF using ReportLab."""
    logger.info("Inicio da geracao de PDF fallback. xml=%s nsu=%s", data.xml_path, nsu)
    buffer = BytesIO()
    try:
        pdf = canvas.Canvas(buffer, pagesize=A4)
        width, height = A4
        margin = 12 * mm
        content_width = width - (margin * 2)
        y = height - margin

        def text(value: str | None) -> str:
            return str(value).strip() if value else "Nao informado"

        def draw_title() -> None:
            nonlocal y
            pdf.setFillColor(colors.HexColor("#15364F"))
            pdf.roundRect(margin, y - 30 * mm, content_width, 30 * mm, 6, fill=1, stroke=0)
            pdf.setFillColor(colors.white)
            pdf.setFont("Helvetica-Bold", 18)
            pdf.drawString(margin + 8 * mm, y - 10 * mm, "DANFSe")
            pdf.setFont("Helvetica-Bold", 10)
            pdf.drawString(margin + 8 * mm, y - 16 * mm, "Documento Auxiliar da NFS-e")
            pdf.setFont("Helvetica", 8.5)
            pdf.drawString(margin + 8 * mm, y - 22 * mm, "PDF gerado localmente a partir do XML oficial")
            y -= 34 * mm

        def ensure_space(required_height: float) -> None:
            nonlocal y
            if y - required_height < margin:
                draw_footer()
                pdf.showPage()
                restart_page()

        def restart_page() -> None:
            nonlocal y
            y = height - margin
            pdf.setStrokeColor(colors.HexColor("#CBD5E1"))
            pdf.setFillColor(colors.black)

        def fit_lines(value: str, max_chars: int) -> list[str]:
            candidate = text(value)
            words = candidate.split()
            if not words:
                return [candidate]
            lines: list[str] = []
            current = words[0]
            for word in words[1:]:
                proposal = f"{current} {word}"
                if len(proposal) <= max_chars:
                    current = proposal
                else:
                    lines.append(current)
                    current = word
            lines.append(current)
            return lines

        def draw_key_value_grid(title: str, rows: list[tuple[str, str | None]], *, columns: int = 2) -> None:
            nonlocal y
            filtered = list(rows)
            if not filtered:
                return

            column_count = max(1, columns)
            column_width = content_width / column_count
            row_heights: list[float] = []
            chunked: list[list[tuple[str, str | None]]] = []
            for index in range(0, len(filtered), column_count):
                chunk = filtered[index : index + column_count]
                chunked.append(chunk)
                max_height = 0.0
                for label, value in chunk:
                    max_height = max(max_height, 9 + (len(fit_lines(text(value), 38)) * 4.3) + 7)
                row_heights.append(max(18, max_height))

            block_height = 11 + sum(row_heights)
            ensure_space(block_height + 6)

            top = y
            pdf.setStrokeColor(colors.HexColor("#B7C7D7"))
            pdf.setFillColor(colors.HexColor("#F3F7FB"))
            pdf.roundRect(margin, top - block_height, content_width, block_height, 5, fill=1, stroke=1)
            pdf.setFillColor(colors.HexColor("#15364F"))
            pdf.setFont("Helvetica-Bold", 10)
            pdf.drawString(margin + 4 * mm, top - 7, title)

            cursor_y = top - 13
            for row_index, chunk in enumerate(chunked):
                current_height = row_heights[row_index]
                pdf.setStrokeColor(colors.HexColor("#D5DFE8"))
                pdf.line(margin, cursor_y - current_height, margin + content_width, cursor_y - current_height)
                for column_index, (label, value) in enumerate(chunk):
                    x = margin + (column_index * column_width)
                    if column_index > 0:
                        pdf.line(x, cursor_y, x, cursor_y - current_height)
                    pdf.setFillColor(colors.HexColor("#64748B"))
                    pdf.setFont("Helvetica-Bold", 7.5)
                    pdf.drawString(x + 3 * mm, cursor_y - 5, label.upper())
                    pdf.setFillColor(colors.black)
                    pdf.setFont("Helvetica", 8.4)
                    line_y = cursor_y - 10
                    for line in fit_lines(text(value), 38):
                        pdf.drawString(x + 3 * mm, line_y, line)
                        line_y -= 4.2
                cursor_y -= current_height

            y = top - block_height - 4

        def draw_long_text_block(title: str, value: str | None) -> None:
            nonlocal y
            if not value:
                return
            lines = fit_lines(text(value), 118)
            block_height = 12 + (len(lines) * 4.5)
            ensure_space(block_height + 6)
            pdf.setStrokeColor(colors.HexColor("#B7C7D7"))
            pdf.setFillColor(colors.HexColor("#F9FBFD"))
            pdf.roundRect(margin, y - block_height, content_width, block_height, 5, fill=1, stroke=1)
            pdf.setFillColor(colors.HexColor("#15364F"))
            pdf.setFont("Helvetica-Bold", 10)
            pdf.drawString(margin + 4 * mm, y - 7, title)
            pdf.setFillColor(colors.black)
            pdf.setFont("Helvetica", 8.5)
            line_y = y - 13
            for line in lines:
                pdf.drawString(margin + 4 * mm, line_y, line)
                line_y -= 4.5
            y -= block_height + 4

        def draw_identification_header() -> None:
            nonlocal y
            qr_side = 28 * mm
            info_width = content_width - qr_side - 6 * mm
            block_height = 34 * mm
            ensure_space(block_height + 6)

            top = y
            pdf.setStrokeColor(colors.HexColor("#B7C7D7"))
            pdf.setFillColor(colors.white)
            pdf.roundRect(margin, top - block_height, content_width, block_height, 5, fill=1, stroke=1)

            info_rows = [
                ("Chave de acesso", data.codigo_verificacao),
                ("Numero da NFS-e", data.numero_nfse),
                ("Competencia", data.competencia),
                ("Emissao", data.data_emissao.strftime("%d/%m/%Y %H:%M:%S") if data.data_emissao else None),
                ("Numero DPS", data.numero_dps),
                ("Serie DPS", data.serie_dps),
                ("NSU", nsu),
            ]
            left = margin + 3 * mm
            row_y = top - 6
            pdf.setFillColor(colors.HexColor("#64748B"))
            pdf.setFont("Helvetica-Bold", 7.2)
            for label, value in info_rows:
                if not value:
                    continue
                pdf.drawString(left, row_y, label.upper())
                pdf.setFillColor(colors.black)
                pdf.setFont("Helvetica", 8.4)
                for line in fit_lines(text(value), 54):
                    row_y -= 4.2
                    pdf.drawString(left, row_y, line)
                row_y -= 3.5
                pdf.setFillColor(colors.HexColor("#64748B"))
                pdf.setFont("Helvetica-Bold", 7.2)

            qr_value = data.qr_code_url or PUBLIC_QUERY_URL
            qr = QrCodeWidget(qr_value)
            bounds = qr.getBounds()
            drawing = Drawing(
                qr_side,
                qr_side,
                transform=[qr_side / (bounds[2] - bounds[0]), 0, 0, qr_side / (bounds[3] - bounds[1]), 0, 0],
            )
            drawing.add(qr)
            renderPDF.draw(drawing, pdf, margin + info_width + 6 * mm, top - qr_side - 4 * mm)
            pdf.setFillColor(colors.HexColor("#64748B"))
            pdf.setFont("Helvetica", 6.7)
            pdf.drawCentredString(margin + info_width + 20 * mm, top - qr_side - 7 * mm, "Consulta publica")
            y -= block_height + 4

        def draw_footer() -> None:
            footer_y = 11 * mm
            pdf.setStrokeColor(colors.HexColor("#D5DFE8"))
            pdf.line(margin, footer_y + 6, width - margin, footer_y + 6)
            pdf.setFillColor(colors.HexColor("#475569"))
            pdf.setFont("Helvetica", 7.5)
            pdf.drawString(margin, footer_y, f"XML de origem: {text(Path(data.xml_path).name if data.xml_path else None)}")
            pdf.drawRightString(width - margin, footer_y, f"Gerado em {db_now().strftime('%d/%m/%Y %H:%M:%S')}")

        pdf.setTitle("DANFSe - Documento Auxiliar da NFS-e")
        pdf.setAuthor(settings.app_name)
        restart_page()
        draw_title()
        draw_identification_header()
        draw_key_value_grid(
            "Emitente / Prestador",
            [
                ("CNPJ/CPF", data.cnpj_prestador),
                ("Razao social", data.nome_prestador),
                ("Inscricao municipal", data.inscricao_municipal_prestador),
                ("Municipio", data.municipio_prestador or data.municipio),
                ("Endereco", data.endereco_prestador),
                ("Regime tributario", data.regime_tributario),
            ],
        )
        draw_key_value_grid(
            "Tomador",
            [
                ("CNPJ/CPF", data.cnpj_tomador),
                ("Razao social", data.nome_tomador),
                ("Municipio", data.municipio_tomador),
                ("Endereco", data.endereco_tomador),
            ],
        )
        draw_key_value_grid(
            "Intermediario",
            [
                ("CNPJ/CPF", data.cnpj_intermediario),
                ("Razao social", data.nome_intermediario),
            ],
            columns=2,
        )
        draw_key_value_grid(
            "Servico prestado",
            [
                ("Codigo tributacao", data.codigo_tributacao_municipal),
                ("Municipio prestacao", data.municipio_prestacao or data.municipio),
                ("Municipio incidencia", data.municipio),
            ],
            columns=2,
        )
        draw_long_text_block("Descricao do servico", data.discriminacao)
        draw_key_value_grid(
            "Tributacao",
            [
                ("ISSQN", data.issqn),
                ("Aliquota ISSQN", data.aliquota_issqn),
                ("ISSQN retido", data.issqn_retido),
                ("IRRF", data.irrf),
                ("Contribuicoes federais", data.contribuicoes_federais),
                ("Tributos aproximados", data.tributos_aproximados),
            ],
            columns=2,
        )
        draw_key_value_grid(
            "Ajustes IBS/CBS",
            [
                ("Finalidade NFS-e", data.fin_nfse),
                ("Tipo debito", data.tp_nfse_debito),
                ("Tipo credito", data.tp_nfse_credito),
                ("Valor ajuste BC", data.valor_ajuste_bc),
                ("Calc ajuste BC ISSQN", data.valor_calc_ajuste_bc_issqn),
                ("Calc ajuste BC IBS/CBS", data.valor_calc_ajuste_bc_ibscbs),
            ],
            columns=2,
        )
        draw_key_value_grid(
            "Valores",
            [
                ("Valor do servico", data.valor_servico),
                ("Deducoes", data.deducoes),
                ("Valor liquido", data.valor_liquido),
            ],
            columns=2,
        )
        draw_long_text_block("Informacoes complementares", data.informacoes_complementares)
        draw_footer()
        pdf.save()
    except Exception:
        logger.exception("Falha durante a geracao do DANFSe fallback em memoria. xml=%s nsu=%s", data.xml_path, nsu)
        raise

    payload = buffer.getvalue()
    validate_generated_pdf_bytes(payload)
    logger.info("PDF salvo: %s bytes - strategy=primary_local_generation", len(payload))
    logger.info("PDF local gerado em memoria. bytes=%s xml=%s", len(payload), data.xml_path)
    return payload


def validate_generated_pdf_bytes(payload: bytes | None) -> None:
    """Apply lightweight guards before any disk persistence."""
    normalized_payload = payload or b""
    size = len(normalized_payload)
    if size < MIN_GENERATED_PDF_BYTES:
        raise ValueError(f"PDF gerado muito pequeno ({size} bytes)")
    if not normalized_payload.startswith(b"%PDF"):
        raise ValueError("PDF nao comeca com cabecalho valido")
    if b"%%EOF" not in normalized_payload[-50:]:
        raise ValueError("PDF nao tem marcador %%EOF no final")


def validate_pdf_file(file_path: Path) -> PdfValidationResult:
    """Validate a PDF already written to disk."""
    try:
        payload = file_path.read_bytes()
    except OSError as exc:
        return PdfValidationResult(valid=False, reason=f"falha ao ler PDF: {exc}")
    result = validate_pdf_bytes(payload)
    logger.info(
        "Validacao de PDF em disco. caminho=%s valido=%s motivo=%s paginas=%s texto=%s bytes=%s",
        file_path,
        result.valid,
        result.reason,
        result.page_count,
        result.text_length,
        result.size_bytes,
    )
    return result


def validate_pdf_bytes(payload: bytes | None) -> PdfValidationResult:
    """Validate that the PDF has real content and extractable text."""
    if not payload:
        return PdfValidationResult(valid=False, reason="PDF vazio", size_bytes=0)
    size = len(payload)
    if size < MIN_PDF_BYTES:
        return PdfValidationResult(valid=False, reason=f"PDF menor que {MIN_PDF_BYTES} bytes", size_bytes=size)
    if not payload.startswith(b"%PDF"):
        return PdfValidationResult(valid=False, reason="conteudo nao inicia com %PDF", size_bytes=size)

    try:
        reader = PdfReader(BytesIO(payload))
        page_count = len(reader.pages)
        extracted = "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception as exc:
        return PdfValidationResult(valid=False, reason=f"pypdf nao conseguiu ler o PDF: {exc}", size_bytes=size)

    if page_count < 1:
        return PdfValidationResult(valid=False, reason="PDF sem paginas", size_bytes=size, page_count=page_count)

    missing = [marker for marker in REQUIRED_TEXT_MARKERS if marker not in extracted]
    if missing:
        return PdfValidationResult(
            valid=False,
            reason=f"PDF sem texto minimo: {', '.join(missing)}",
            page_count=page_count,
            extracted_text=extracted,
            size_bytes=size,
        )

    return PdfValidationResult(valid=True, page_count=page_count, extracted_text=extracted, size_bytes=size)
