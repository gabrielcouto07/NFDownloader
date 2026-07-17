"""Sequential catalog update with one cursor and a durable inbox."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone

from app.adn.client import AdnDistributionClient
from app.adn.exceptions import AdnRateLimitError, AdnRejectionError
from app.catalog.coverage_service import CoverageService
from app.catalog.cursor_repository import CursorRepository
from app.catalog.inbox_repository import InboxRepository
from app.catalog.models import ProcessingSummary, SyncSummary
from app.catalog.processor import BatchProcessor


class CatalogSyncService:
    def __init__(
        self,
        *,
        client: AdnDistributionClient,
        cursors: CursorRepository,
        inbox: InboxRepository,
        processor: BatchProcessor,
        coverage: CoverageService,
    ):
        self.client = client
        self.cursors = cursors
        self.inbox = inbox
        self.processor = processor
        self.coverage = coverage

    def sync(
        self,
        company_cnpj: str,
        environment: str,
        *,
        max_batches: int = 1000,
        cancelled: Callable[[], bool] = lambda: False,
        on_progress: Callable[[str, int, int], None] | None = None,
    ) -> SyncSummary:
        lease_id = self.cursors.acquire(company_cnpj, environment)
        batches = read = cataloged = unsupported = failed = 0
        reached_end = False
        was_cancelled = False
        try:
            for pending in self.inbox.pending(company_cnpj, environment):
                if on_progress:
                    on_progress("Processando lote pendente", batches, read)
                response = self.client.parse_batch_payload(
                    self.inbox.load_payload(pending),
                    requested_nsu=pending.requested_nsu,
                )
                if pending.last_nsu is not None:
                    self.cursors.advance(
                        company_cnpj,
                        environment,
                        pending.last_nsu,
                        http_status=response.http_status,
                    )
                else:
                    self.cursors.record_empty_success(
                        company_cnpj,
                        environment,
                        response.http_status,
                    )
                summary = self._process(company_cnpj, environment, pending, response)
                batches += 1
                read += summary.read
                cataloged += summary.cataloged
                unsupported += summary.unsupported
                failed += summary.failed
                if not response.items:
                    reached_end = True

            cursor = self.cursors.get_or_create(company_cnpj, environment)
            now = datetime.now(timezone.utc)
            if cursor.blocked_until and cursor.blocked_until > now:
                seconds = max(1, int((cursor.blocked_until - now).total_seconds()))
                raise AdnRateLimitError(
                    "O serviço oficial solicitou uma pausa.",
                    blocked_until=cursor.blocked_until,
                    retry_after_seconds=seconds,
                )

            while batches < max(1, max_batches) and not reached_end:
                if cancelled():
                    was_cancelled = True
                    break
                self.cursors.renew(company_cnpj, environment, lease_id)
                requested_nsu = self.cursors.next_requested_nsu(company_cnpj, environment)
                if on_progress:
                    on_progress("Atualizando catálogo", batches, read)
                try:
                    response = self.client.fetch_batch(
                        requested_nsu,
                        company_cnpj=company_cnpj,
                        batch_mode=True,
                    )
                except AdnRateLimitError as exc:
                    self.cursors.block_until(
                        company_cnpj,
                        environment,
                        exc.blocked_until,
                    )
                    raise
                except AdnRejectionError as exc:
                    if exc.raw_payload:
                        response = self.client.parse_batch_payload(
                            exc.raw_payload,
                            requested_nsu=requested_nsu,
                            http_status=exc.http_status,
                        )
                        inbox_batch = self.inbox.save_received(
                            company_cnpj, environment, response
                        )
                        self.inbox.mark_failed(inbox_batch.id, exc.error_code, str(exc))
                    raise

                inbox_batch = self.inbox.save_received(company_cnpj, environment, response)
                # The complete raw response is durable at this point. Only now may the
                # monotonic cursor be committed.
                if response.last_nsu is not None:
                    self.cursors.advance(
                        company_cnpj,
                        environment,
                        response.last_nsu,
                        http_status=response.http_status,
                    )
                else:
                    self.cursors.record_empty_success(
                        company_cnpj, environment, response.http_status
                    )
                summary = self._process(
                    company_cnpj, environment, inbox_batch, response
                )
                batches += 1
                read += summary.read
                cataloged += summary.cataloged
                unsupported += summary.unsupported
                failed += summary.failed
                if not response.items:
                    reached_end = True
                    break
                if cancelled():
                    was_cancelled = True
                    break

            self.coverage.record_sync(
                company_cnpj,
                environment,
                initial_load_completed=reached_end,
            )
            return SyncSummary(
                batches,
                read,
                cataloged,
                unsupported,
                failed,
                reached_end,
                was_cancelled,
            )
        finally:
            self.cursors.release(company_cnpj, environment, lease_id)

    def _process(self, company_cnpj, environment, batch, response) -> ProcessingSummary:
        try:
            return self.processor.process(
                company_cnpj=company_cnpj,
                environment=environment,
                batch=batch,
                response=response,
            )
        except Exception as exc:
            self.inbox.mark_failed(batch.id, type(exc).__name__, str(exc))
            raise
