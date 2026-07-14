"""Responsive Qt controller for the catalog workflow."""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, QThread, Signal

from app.desktop.workflow import CatalogQueryRequest, DesktopWorkflowService


class WorkflowWorker(QThread):
    progress = Signal(str, int, int)
    completed = Signal(object)
    failed = Signal(str, str)

    def __init__(
        self,
        service: DesktopWorkflowService,
        thumbprint: str,
        request: CatalogQueryRequest | None,
    ):
        super().__init__()
        self.service = service
        self.thumbprint = thumbprint
        self.request = request
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self) -> None:
        try:
            if self.request is None:
                result = self.service.update_catalog(
                    self.thumbprint,
                    cancelled=self._cancelled.is_set,
                    progress=self.progress.emit,
                )
            else:
                result = self.service.execute(
                    self.thumbprint,
                    self.request,
                    cancelled=self._cancelled.is_set,
                    progress=self.progress.emit,
                )
            self.completed.emit(result)
        except Exception as exc:
            self.failed.emit(type(exc).__name__, str(exc))


class CatalogController(QObject):
    certificates_loaded = Signal(object)
    certificate_verified = Signal(object)
    catalog_coverage_loaded = Signal(object)
    operation_started = Signal(str)
    progress_changed = Signal(str, int, int)
    operation_completed = Signal(object)
    operation_failed = Signal(str, str)

    def __init__(self, service: DesktopWorkflowService):
        super().__init__()
        self.service = service
        self.worker: WorkflowWorker | None = None

    def load_certificates(self) -> None:
        try:
            self.certificates_loaded.emit(self.service.list_certificates())
        except Exception as exc:
            self.operation_failed.emit(type(exc).__name__, str(exc))

    def verify_certificate(self, thumbprint: str) -> None:
        try:
            validation = self.service.verify_certificate(thumbprint)
            self.certificate_verified.emit(validation)
            if validation.valid:
                self.catalog_coverage_loaded.emit(
                    self.service.get_catalog_coverage(thumbprint)
                )
        except Exception as exc:
            self.operation_failed.emit(type(exc).__name__, str(exc))

    def update_catalog(self, thumbprint: str) -> None:
        self._start(thumbprint, None, "Atualizando catálogo")

    def execute(self, thumbprint: str, request: CatalogQueryRequest) -> None:
        self._start(thumbprint, request, "Consultando e baixando")

    def cancel(self) -> None:
        if self.worker:
            self.worker.cancel()

    def shutdown(self) -> bool:
        if not self.worker or not self.worker.isRunning():
            return True
        self.worker.cancel()
        return self.worker.wait(30_000)

    def _start(
        self,
        thumbprint: str,
        request: CatalogQueryRequest | None,
        label: str,
    ) -> None:
        if self.worker and self.worker.isRunning():
            raise RuntimeError("Já existe uma operação em andamento.")
        self.worker = WorkflowWorker(self.service, thumbprint, request)
        self.worker.progress.connect(self.progress_changed)
        self.worker.completed.connect(self.operation_completed)
        self.worker.failed.connect(self.operation_failed)
        self.worker.finished.connect(self._finished)
        self.operation_started.emit(label)
        self.worker.start()

    def _finished(self) -> None:
        if self.worker:
            self.worker.deleteLater()
        self.worker = None
