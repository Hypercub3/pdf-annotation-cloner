"""Background QThread workers for non-blocking GUI operations."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QThread, Signal

from pdf_cloner.bundle import load_pdfclone_bundle, load_xfdf
from pdf_cloner.engine import PdfInspection, TransferEngine
from pdf_cloner.matcher import estimate_content_transform
from pdf_cloner.models import (
    BatchJob,
    BatchJobResult,
    BatchJobStatus,
    PageMapping,
    TransferCategory,
    TransferOptions,
)
from pdf_cloner.pdf_io import open_fitz


class InspectWorker(QThread):
    finished_ok = Signal(object)
    failed = Signal(object)

    def __init__(self, path: Path, password: str = "", parent: Any = None) -> None:
        super().__init__(parent)
        self.path = path
        self.password = password

    def run(self) -> None:
        try:
            lower = self.path.name.lower()
            if lower.endswith(".xfdf"):
                bundle = load_xfdf(self.path)
                self.finished_ok.emit(("bundle", bundle))
            elif lower.endswith(".pdfclone.zip") or lower.endswith(".pdfclone.json"):
                bundle = load_pdfclone_bundle(self.path)
                self.finished_ok.emit(("bundle", bundle))
            else:
                info: PdfInspection = TransferEngine().inspect_pdf(
                    self.path, password=self.password
                )
                self.finished_ok.emit(("pdf", info))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(exc)


class AutoMatchWorker(QThread):
    progress = Signal(int, int, str)
    finished_ok = Signal(object)
    failed = Signal(object)

    def __init__(
        self,
        source_path: Path,
        target_path: Path,
        src_password: str = "",
        tgt_password: str = "",
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self.source_path = source_path
        self.target_path = target_path
        self.src_password = src_password
        self.tgt_password = tgt_password

    def run(self) -> None:
        try:
            mapping = TransferEngine().auto_match(
                self.source_path,
                self.target_path,
                source_password=self.src_password,
                target_password=self.tgt_password,
                progress_cb=lambda cur, tot, msg: self.progress.emit(cur, tot, msg),
            )
            self.finished_ok.emit(mapping)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(exc)


class AlignPageWorker(QThread):
    finished_ok = Signal(int, object)
    failed = Signal(object)

    def __init__(
        self,
        source_path: Path,
        target_path: Path,
        src_idx: int,
        tgt_idx: int,
        src_password: str = "",
        tgt_password: str = "",
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self.source_path = source_path
        self.target_path = target_path
        self.src_idx = src_idx
        self.tgt_idx = tgt_idx
        self.src_password = src_password
        self.tgt_password = tgt_password

    def run(self) -> None:
        try:
            sdoc = open_fitz(self.source_path, self.src_password)
            tdoc = open_fitz(self.target_path, self.tgt_password)
            try:
                vt = estimate_content_transform(sdoc, tdoc, self.src_idx, self.tgt_idx)
            finally:
                sdoc.close()
                tdoc.close()
            self.finished_ok.emit(self.src_idx, vt)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(exc)


class TransferWorker(QThread):
    finished_ok = Signal(object)
    failed = Signal(object)

    def __init__(
        self,
        source_path: Path,
        target_path: Path,
        output_path: Path | None,
        mapping: PageMapping,
        options: TransferOptions,
        *,
        is_bundle: bool = False,
        src_password: str = "",
        tgt_password: str = "",
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self.source_path = source_path
        self.target_path = target_path
        self.output_path = output_path
        self.mapping = mapping
        self.options = options
        self.is_bundle = is_bundle
        self.src_password = src_password
        self.tgt_password = tgt_password

    def run(self) -> None:
        try:
            engine = TransferEngine()
            if self.is_bundle:
                rep = engine.import_bundle(
                    self.source_path,
                    self.target_path,
                    self.output_path,
                    mapping=self.mapping,
                    options=self.options,
                    target_password=self.tgt_password,
                )
            else:
                rep = engine.transfer(
                    self.source_path,
                    self.target_path,
                    self.output_path,
                    mapping=self.mapping,
                    options=self.options,
                    source_password=self.src_password,
                    target_password=self.tgt_password,
                )
            self.finished_ok.emit(rep)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(exc)


class ExportWorker(QThread):
    finished_ok = Signal(object)
    failed = Signal(object)

    def __init__(
        self,
        source_path: Path,
        output_path: Path,
        categories: set[TransferCategory],
        src_password: str = "",
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self.source_path = source_path
        self.output_path = output_path
        self.categories = categories
        self.src_password = src_password

    def run(self) -> None:
        try:
            out = TransferEngine().export_bundle(
                self.source_path,
                self.output_path,
                categories=self.categories,
                source_password=self.src_password,
            )
            self.finished_ok.emit(out)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(exc)


class BatchTransferWorker(QThread):
    """Background worker executing one or more ``BatchJob`` items sequentially."""

    job_started = Signal(int)
    job_progress = Signal(int, int, int, str)
    job_finished = Signal(int, object)
    batch_finished = Signal(list)

    def __init__(
        self,
        indexed_jobs: list[tuple[int, BatchJob]],
        options: TransferOptions,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self.indexed_jobs = indexed_jobs
        self.options = options
        self._cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        engine = TransferEngine()
        results: list[tuple[int, BatchJobResult]] = []
        for row_idx, job in self.indexed_jobs:
            if self._cancel_event.is_set():
                job.status = BatchJobStatus.CANCELLED
                job.error = "Cancelled"
                res = BatchJobResult(index=row_idx, job=job, cancelled=True)
                results.append((row_idx, res))
                self.job_finished.emit(row_idx, res)
                continue

            job.status = BatchJobStatus.RUNNING
            job.error = ""
            self.job_started.emit(row_idx)
            try:
                rep = engine.run_batch_job(
                    job,
                    self.options,
                    progress_cb=lambda cur, tot, msg, r=row_idx: self.job_progress.emit(
                        r, cur, tot, msg
                    ),
                )
                job.report = rep
                job.status = (
                    BatchJobStatus.DRY_RUN_OK if rep.dry_run else BatchJobStatus.DONE
                )
                res = BatchJobResult(index=row_idx, job=job, report=rep)
            except Exception as exc:  # noqa: BLE001
                job.status = BatchJobStatus.FAILED
                job.error = str(exc)
                res = BatchJobResult(index=row_idx, job=job, error=exc)

            results.append((row_idx, res))
            self.job_finished.emit(row_idx, res)

        self.batch_finished.emit(results)
