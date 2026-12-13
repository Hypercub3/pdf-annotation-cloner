"""Main PySide6 application window for PDF Annotation Cloner (unified single & batch queue)."""

from __future__ import annotations

import base64
import os
import subprocess
from pathlib import Path
from typing import Any

from PySide6.QtCore import QByteArray, Qt, Signal
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QToolBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdf_cloner import __version__
from pdf_cloner.appliers import preview_remapped_page_labels
from pdf_cloner.bundle import ExtractedBundle
from pdf_cloner.engine import (
    PdfInspection,
    load_manifest,
    load_mapping_file,
    save_manifest,
    save_mapping_file,
)
from pdf_cloner.extractors import expand_page_labels
from pdf_cloner.gui.dialogs import FolderPairDialog
from pdf_cloner.gui.preview_widget import SideBySidePreviewWidget
from pdf_cloner.gui.resources import load_app_icon
from pdf_cloner.gui.workers import (
    AlignPageWorker,
    AutoMatchWorker,
    BatchTransferWorker,
    ExportWorker,
    InspectWorker,
)
from pdf_cloner.matcher import (
    build_identity_mapping,
    build_offset_mapping,
    parse_range_rules,
)
from pdf_cloner.models import (
    AlignmentMode,
    BatchJob,
    BatchJobResult,
    BatchJobStatus,
    BatchMappingMode,
    MergePolicy,
    OutlineNode,
    PageLabelRule,
    PageMapping,
    TransferCategory,
    TransferOptions,
    TransferReport,
    UnmappedPolicy,
    VisualTransform,
)
from pdf_cloner.pdf_io import (
    PdfInvalidPasswordError,
    PdfPasswordRequiredError,
    default_output_path,
)
from pdf_cloner.portable import PortableSettings

_CATEGORY_LABELS = {
    TransferCategory.OUTLINE: "Outline (Bookmarks)",
    TransferCategory.LINKS: "Links (Internal & URI)",
    TransferCategory.PAGE_LABELS: "Page Labels",
    TransferCategory.ANNOTATIONS: "Comments & Annotations",
    TransferCategory.METADATA: "Metadata & Viewer Settings",
}

_STATUS_DISPLAY = {
    BatchJobStatus.PENDING: ("Pending", None),
    BatchJobStatus.RUNNING: ("Running...", QColor(25, 118, 210)),
    BatchJobStatus.DONE: ("Done", QColor(46, 125, 50)),
    BatchJobStatus.DRY_RUN_OK: ("Dry Run OK", QColor(46, 125, 50)),
    BatchJobStatus.FAILED: ("Failed", QColor(200, 40, 40)),
    BatchJobStatus.CANCELLED: ("Cancelled", QColor(230, 120, 20)),
}


class FileDropLineEdit(QLineEdit):
    """Editable QLineEdit that intercepts file drops instead of inserting file:// URIs."""

    file_dropped = Signal(Path)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # type: ignore[override]
        if event.mimeData().hasUrls() and any(
            Path(u.toLocalFile()).is_file() for u in event.mimeData().urls()
        ):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # type: ignore[override]
        if event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                p = Path(u.toLocalFile())
                if p.is_file():
                    self.file_dropped.emit(p)
                    event.acceptProposedAction()
                    return
        super().dropEvent(event)


class MainWindow(QMainWindow):
    """Portable PDF Annotation Cloner main window with unified single & batch queue."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"PDF Annotation Cloner v{__version__} (Portable)")
        icon = load_app_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)
        self.resize(1280, 860)
        self.setAcceptDrops(True)

        self.settings = PortableSettings.load()

        # Queue state
        self.jobs: list[BatchJob] = []
        self._current_job_index: int = -1
        self._active_batch_worker: BatchTransferWorker | None = None

        # Active (selected) job inspection & preview state
        self.source_path: Path | None = None
        self.target_path: Path | None = None
        self.source_password: str = ""
        self.target_password: str = ""
        self.source_is_bundle: bool = False
        self.source_info: PdfInspection | None = None
        self.source_bundle: ExtractedBundle | None = None
        self.target_info: PdfInspection | None = None
        self.mapping: PageMapping | None = None
        self._source_load_seq: int = 0
        self._target_load_seq: int = 0

        self._active_workers: list[Any] = []

        self._build_ui()
        self._apply_settings()
        self._update_run_actions()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        toolbar = QToolBar("Main Toolbar")
        toolbar.setMovable(False)
        self.addToolBar(toolbar)

        self.act_dry_run = toolbar.addAction("Dry Run")
        self.act_dry_run.triggered.connect(lambda: self._run_transfer(dry_run=True))

        self.act_transfer = toolbar.addAction("Run Transfer")
        self.act_transfer.triggered.connect(lambda: self._run_transfer(dry_run=False))

        self.act_run_selected = toolbar.addAction("Run Selected")
        self.act_run_selected.triggered.connect(
            lambda: self._run_transfer(dry_run=False, selected_only=True)
        )

        self.act_cancel = toolbar.addAction("Cancel")
        self.act_cancel.setEnabled(False)
        self.act_cancel.triggered.connect(self._cancel_batch)

        toolbar.addSeparator()
        self.act_export = toolbar.addAction("Export Bundle...")
        self.act_export.triggered.connect(self._export_bundle_dialog)

        self.act_open_out = toolbar.addAction("Open Output Folder")
        self.act_open_out.triggered.connect(self._open_output_folder)

        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)

        self.main_vsplitter = QSplitter(Qt.Orientation.Vertical)
        main_layout.addWidget(self.main_vsplitter, 1)

        # Top: Transfer Queue + Selected Pair Files Bar
        queue_box = QGroupBox(
            "Transfer Queue — Single Pair or Batch (Drag & Drop PDFs, Bundles, or 2 Folders)"
        )
        queue_layout = QVBoxLayout(queue_box)

        q_toolbar = QHBoxLayout()
        self.btn_add_pair = QPushButton("Add Pair")
        self.btn_add_pair.clicked.connect(self._add_blank_pair)
        q_toolbar.addWidget(self.btn_add_pair)

        self.btn_add_folders = QPushButton("Add Folders...")
        self.btn_add_folders.clicked.connect(self._add_folders_dialog)
        q_toolbar.addWidget(self.btn_add_folders)

        self.btn_load_manifest = QPushButton("Load Manifest...")
        self.btn_load_manifest.clicked.connect(self._load_manifest_dialog)
        q_toolbar.addWidget(self.btn_load_manifest)

        self.btn_save_manifest = QPushButton("Save Manifest...")
        self.btn_save_manifest.clicked.connect(self._save_manifest_dialog)
        q_toolbar.addWidget(self.btn_save_manifest)

        self.btn_set_output_dir = QPushButton("Set Output Folder...")
        self.btn_set_output_dir.clicked.connect(self._set_batch_output_folder)
        q_toolbar.addWidget(self.btn_set_output_dir)

        self.btn_apply_mapping_all = QPushButton("Apply Mapping to All")
        self.btn_apply_mapping_all.clicked.connect(self._apply_mapping_to_all)
        q_toolbar.addWidget(self.btn_apply_mapping_all)

        self.btn_retry_failed = QPushButton("Retry Failed")
        self.btn_retry_failed.clicked.connect(
            lambda: self._run_transfer(dry_run=False, retry_failed_only=True)
        )
        q_toolbar.addWidget(self.btn_retry_failed)

        q_toolbar.addStretch()

        self.btn_remove_job = QPushButton("Remove")
        self.btn_remove_job.clicked.connect(self._remove_selected_job)
        q_toolbar.addWidget(self.btn_remove_job)

        self.btn_clear_jobs = QPushButton("Clear")
        self.btn_clear_jobs.clicked.connect(self._clear_all_jobs)
        q_toolbar.addWidget(self.btn_clear_jobs)

        queue_layout.addLayout(q_toolbar)

        self.queue_table = QTableWidget(0, 6)
        self.queue_table.setHorizontalHeaderLabels(
            ["Run", "Source", "Target", "Mapping", "Output", "Status"]
        )
        self.queue_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.queue_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.queue_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.queue_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.queue_table.itemChanged.connect(self._on_queue_item_changed)
        self.queue_table.currentCellChanged.connect(self._on_queue_current_cell_changed)
        queue_layout.addWidget(self.queue_table, 1)

        # Selected pair files bar
        files_form = QFormLayout()
        files_form.setContentsMargins(0, 4, 0, 0)

        src_row = QHBoxLayout()
        self.src_edit = FileDropLineEdit()
        self.src_edit.setPlaceholderText("Source PDF or Portable Bundle (.pdfclone.zip / .json / .xfdf)")
        self.src_edit.editingFinished.connect(self._on_source_edit_finished)
        self.src_edit.file_dropped.connect(self.load_source)
        btn_src = QPushButton("Browse Source...")
        btn_src.clicked.connect(self._browse_source)
        src_row.addWidget(self.src_edit, 1)
        src_row.addWidget(btn_src)
        files_form.addRow("Source:", src_row)

        tgt_row = QHBoxLayout()
        self.tgt_edit = FileDropLineEdit()
        self.tgt_edit.setPlaceholderText("Target PDF (book version to receive customizations)")
        self.tgt_edit.editingFinished.connect(self._on_target_edit_finished)
        self.tgt_edit.file_dropped.connect(self.load_target)
        btn_tgt = QPushButton("Browse Target...")
        btn_tgt.clicked.connect(self._browse_target)
        tgt_row.addWidget(self.tgt_edit, 1)
        tgt_row.addWidget(btn_tgt)
        files_form.addRow("Target:", tgt_row)

        out_row = QHBoxLayout()
        self.out_edit = QLineEdit()
        self.out_edit.setPlaceholderText("Output PDF (defaults to <target>_cloned.pdf)")
        self.out_edit.editingFinished.connect(self._on_output_edit_finished)
        btn_out = QPushButton("Browse Output...")
        btn_out.clicked.connect(self._browse_output)
        self.chk_in_place = QCheckBox("In-Place (auto .bak)")
        self.chk_in_place.toggled.connect(self._on_in_place_toggled)
        out_row.addWidget(self.out_edit, 1)
        out_row.addWidget(btn_out)
        out_row.addWidget(self.chk_in_place)
        files_form.addRow("Output:", out_row)

        queue_layout.addLayout(files_form)
        self.main_vsplitter.addWidget(queue_box)

        # Bottom splitter: left config, right 4-tab workspace
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_vsplitter.addWidget(self.splitter)
        self.main_vsplitter.setSizes([210, 560])

        # Left panel
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)

        cat_group = QGroupBox("Categories & Merge Policy")
        cat_layout = QVBoxLayout(cat_group)
        self.cat_checks: dict[TransferCategory, QCheckBox] = {}
        self.cat_policies: dict[TransferCategory, QComboBox] = {}

        for cat in TransferCategory:
            row = QHBoxLayout()
            chk = QCheckBox(_CATEGORY_LABELS[cat])
            chk.setChecked(cat != TransferCategory.METADATA)
            chk.toggled.connect(self._refresh_outline_and_labels_preview)
            combo = QComboBox()
            combo.addItems(["replace", "merge", "skip"])
            combo.setCurrentText(
                "replace"
                if cat in {TransferCategory.OUTLINE, TransferCategory.PAGE_LABELS}
                else "merge"
            )
            combo.currentTextChanged.connect(self._refresh_outline_and_labels_preview)
            row.addWidget(chk, 1)
            row.addWidget(combo)
            cat_layout.addLayout(row)
            self.cat_checks[cat] = chk
            self.cat_policies[cat] = combo

        left_layout.addWidget(cat_group)

        align_group = QGroupBox("Alignment & Unmapped Handling")
        align_form = QFormLayout(align_group)

        self.align_combo = QComboBox()
        self.align_combo.addItem("Page-Box Proportional (Recommended)", AlignmentMode.PAGE_BOX.value)
        self.align_combo.addItem("Exact 1:1 Coordinates", AlignmentMode.EXACT.value)
        self.align_combo.addItem("Content-Aware Visual Alignment", AlignmentMode.CONTENT_AWARE.value)
        self.align_combo.currentIndexChanged.connect(self._on_alignment_changed)
        align_form.addRow("Coordinate Mode:", self.align_combo)

        self.unmapped_combo = QComboBox()
        self.unmapped_combo.addItem("Preserve Unlinked Headings", UnmappedPolicy.PRESERVE_UNLINKED.value)
        self.unmapped_combo.addItem("Snap to Nearest Mapped Page", UnmappedPolicy.SNAP_NEAREST.value)
        self.unmapped_combo.addItem("Drop Unmapped Items", UnmappedPolicy.DROP.value)
        self.unmapped_combo.currentIndexChanged.connect(self._refresh_outline_and_labels_preview)
        align_form.addRow("Unmapped Pages:", self.unmapped_combo)

        left_layout.addWidget(align_group)

        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        left_layout.addWidget(self.progress_bar)
        left_layout.addStretch()

        self.splitter.addWidget(left_panel)

        # Right 4-tab workspace
        self.tabs = QTabWidget()
        self.splitter.addWidget(self.tabs)
        self.splitter.setSizes([350, 890])

        self._build_mapping_tab()
        self._build_preview_tab()
        self._build_outline_labels_tab()
        self._build_report_tab()

        self.statusBar().showMessage("Ready — portable config stored in ./config/settings.json")

    def _build_mapping_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        controls = QHBoxLayout()
        btn_ident = QPushButton("1:1 Mapping")
        btn_ident.clicked.connect(self._apply_identity_mapping)
        controls.addWidget(btn_ident)

        controls.addWidget(QLabel("Offset:"))
        self.offset_spin = QSpinBox()
        self.offset_spin.setRange(-5000, 5000)
        controls.addWidget(self.offset_spin)
        btn_offset = QPushButton("Apply Offset")
        btn_offset.clicked.connect(self._apply_offset_mapping)
        controls.addWidget(btn_offset)

        controls.addWidget(QLabel("Ranges:"))
        self.ranges_edit = QLineEdit()
        self.ranges_edit.setPlaceholderText("e.g. 1-12->1-12, 13-400->15-402")
        controls.addWidget(self.ranges_edit, 1)
        btn_ranges = QPushButton("Apply Ranges")
        btn_ranges.clicked.connect(self._apply_range_mapping)
        controls.addWidget(btn_ranges)

        self.btn_auto_match = QPushButton("Auto-Match Pages")
        self.btn_auto_match.clicked.connect(self._run_auto_match)
        controls.addWidget(self.btn_auto_match)

        btn_save_map = QPushButton("Save Map")
        btn_save_map.clicked.connect(self._save_mapping_dialog)
        controls.addWidget(btn_save_map)

        btn_load_map = QPushButton("Load Map")
        btn_load_map.clicked.connect(self._load_mapping_dialog)
        controls.addWidget(btn_load_map)

        layout.addLayout(controls)

        self.map_table = QTableWidget(0, 6)
        self.map_table.setHorizontalHeaderLabels(
            ["Source Page", "Source Label", "Target Page (1-based, blank=unmapped)", "Target Label", "Confidence", "Method"]
        )
        self.map_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.map_table.cellChanged.connect(self._on_map_cell_changed)
        self.map_table.cellDoubleClicked.connect(self._on_map_row_double_clicked)
        layout.addWidget(self.map_table, 1)

        self.tabs.addTab(tab, "1. Page Mapping")

    def _build_preview_tab(self) -> None:
        self.preview_widget = SideBySidePreviewWidget()
        self.preview_widget.compute_align_requested.connect(self._run_align_page)
        self.preview_widget.nudge_changed.connect(self._on_nudge_changed)
        self.tabs.addTab(self.preview_widget, "2. Visual Preview & Alignment")

    def _build_outline_labels_tab(self) -> None:
        tab = QWidget()
        layout = QHBoxLayout(tab)

        left = QVBoxLayout()
        left.addWidget(QLabel("Outline (Bookmarks) Preview — Red = Unmapped Page"))
        self.outline_tree = QTreeWidget()
        self.outline_tree.setHeaderLabels(["Title", "Source Page", "Remapped Target"])
        left.addWidget(self.outline_tree, 1)
        layout.addLayout(left, 1)

        right = QVBoxLayout()
        right.addWidget(QLabel("Page Labels Preview (First 200 Target Pages)"))
        self.labels_table = QTableWidget(0, 2)
        self.labels_table.setHorizontalHeaderLabels(["Target Page #", "Resulting Label"])
        self.labels_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        right.addWidget(self.labels_table, 1)
        layout.addLayout(right, 1)

        self.tabs.addTab(tab, "3. Outline & Page Labels")

    def _build_report_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        self.report_table = QTableWidget(0, 7)
        self.report_table.setHorizontalHeaderLabels(
            ["Category", "Added", "Replaced", "Merged", "Dup Skipped", "Unmapped Skipped", "Snapped"]
        )
        self.report_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.report_table, 1)

        layout.addWidget(QLabel("Transfer Log & Warnings:"))
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        layout.addWidget(self.log_text, 1)

        self.tabs.addTab(tab, "4. Dry Run & Log")

    # ------------------------------------------------------------------
    # Settings Persistence
    # ------------------------------------------------------------------

    def _apply_settings(self) -> None:
        for cat, chk in self.cat_checks.items():
            chk.setChecked(self.settings.categories.get(cat.value, True))
        for cat, combo in self.cat_policies.items():
            combo.setCurrentText(self.settings.merge_policies.get(cat.value, "merge"))
        idx = self.align_combo.findData(self.settings.alignment_mode)
        if idx >= 0:
            self.align_combo.setCurrentIndex(idx)
        uidx = self.unmapped_combo.findData(self.settings.unmapped_policy)
        if uidx >= 0:
            self.unmapped_combo.setCurrentIndex(uidx)
        self.chk_in_place.setChecked(self.settings.in_place)
        if self.settings.window_geometry_b64:
            try:
                raw = base64.b64decode(self.settings.window_geometry_b64.encode("ascii"))
                self.restoreGeometry(QByteArray(raw))
            except Exception:  # noqa: BLE001
                pass
        if len(self.settings.splitter_sizes) == 2:
            self.splitter.setSizes(self.settings.splitter_sizes)
        if len(self.settings.queue_splitter_sizes) == 2:
            self.main_vsplitter.setSizes(self.settings.queue_splitter_sizes)

    def _save_settings(self) -> None:
        self.settings.categories = {c.value: chk.isChecked() for c, chk in self.cat_checks.items()}
        self.settings.merge_policies = {
            c.value: cmb.currentText() for c, cmb in self.cat_policies.items()
        }
        self.settings.alignment_mode = str(self.align_combo.currentData())
        self.settings.unmapped_policy = str(self.unmapped_combo.currentData())
        self.settings.in_place = self.chk_in_place.isChecked()
        self.settings.window_geometry_b64 = base64.b64encode(
            bytes(self.saveGeometry())
        ).decode("ascii")
        self.settings.splitter_sizes = self.splitter.sizes()
        self.settings.queue_splitter_sizes = self.main_vsplitter.sizes()
        self.settings.save()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._save_settings()
        self.preview_widget.close_docs()
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # Queue Management
    # ------------------------------------------------------------------

    def _current_job(self) -> BatchJob | None:
        if 0 <= self._current_job_index < len(self.jobs):
            return self.jobs[self._current_job_index]
        return None

    def _ensure_current_job(self) -> BatchJob:
        job = self._current_job()
        if job is not None:
            return job
        job = BatchJob()
        self.jobs.append(job)
        self._refresh_queue_table()
        self._select_job(len(self.jobs) - 1, inspect_files=False)
        return job

    def _refresh_queue_table(self) -> None:
        self.queue_table.blockSignals(True)
        self.queue_table.setRowCount(len(self.jobs))
        for row, job in enumerate(self.jobs):
            self._populate_queue_row(row, job)
        if 0 <= self._current_job_index < len(self.jobs):
            self.queue_table.setCurrentCell(self._current_job_index, 1)
        self.queue_table.blockSignals(False)
        self._update_run_actions()

    def _populate_queue_row(self, row: int, job: BatchJob) -> None:
        chk_item = QTableWidgetItem()
        chk_item.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsUserCheckable
        )
        chk_item.setCheckState(
            Qt.CheckState.Checked if job.enabled else Qt.CheckState.Unchecked
        )

        src_text = job.source_path.name if job.source_path else "(none)"
        src_item = QTableWidgetItem(src_text)
        if job.source_path:
            src_item.setToolTip(str(job.source_path))

        tgt_text = job.target_path.name if job.target_path else "(none)"
        tgt_item = QTableWidgetItem(tgt_text)
        if job.target_path:
            tgt_item.setToolTip(str(job.target_path))

        map_item = QTableWidgetItem(job.mapping_summary())

        if self.chk_in_place.isChecked() and job.in_place_override is not False:
            out_text = "<in-place (.bak)>"
            out_tip = str(job.target_path) if job.target_path else ""
        elif job.output_path is not None:
            out_text = job.output_path.name
            out_tip = str(job.output_path)
        elif job.target_path is not None:
            def_out = default_output_path(job.target_path)
            out_text = def_out.name
            out_tip = str(def_out)
        else:
            out_text = "(auto)"
            out_tip = ""
        out_item = QTableWidgetItem(out_text)
        if out_tip:
            out_item.setToolTip(out_tip)

        status_label, status_color = _STATUS_DISPLAY[job.status]
        if job.status == BatchJobStatus.FAILED and job.error:
            status_label = f"Failed: {job.error[:40]}"
        status_item = QTableWidgetItem(status_label)
        if status_color is not None:
            status_item.setForeground(status_color)
        if job.error:
            status_item.setToolTip(job.error)

        self.queue_table.setItem(row, 0, chk_item)
        self.queue_table.setItem(row, 1, src_item)
        self.queue_table.setItem(row, 2, tgt_item)
        self.queue_table.setItem(row, 3, map_item)
        self.queue_table.setItem(row, 4, out_item)
        self.queue_table.setItem(row, 5, status_item)

    def _refresh_queue_row(self, row: int) -> None:
        if not (0 <= row < len(self.jobs)):
            return
        self.queue_table.blockSignals(True)
        self._populate_queue_row(row, self.jobs[row])
        self.queue_table.blockSignals(False)
        self._update_run_actions()

    def _on_queue_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        row = item.row()
        if 0 <= row < len(self.jobs):
            self.jobs[row].enabled = item.checkState() == Qt.CheckState.Checked
            self._update_run_actions()

    def _on_queue_current_cell_changed(
        self, current_row: int, _current_col: int, prev_row: int, _prev_col: int
    ) -> None:
        if current_row != prev_row and current_row != self._current_job_index:
            self._select_job(current_row)

    def _select_job(self, row: int, *, inspect_files: bool = True) -> None:
        self._source_load_seq += 1
        self._target_load_seq += 1
        self.preview_widget.close_docs()

        self.source_info = None
        self.source_bundle = None
        self.target_info = None
        self.source_is_bundle = False
        self.mapping = None
        self.map_table.setRowCount(0)
        self.outline_tree.clear()
        self.labels_table.setRowCount(0)

        if not (0 <= row < len(self.jobs)):
            self._current_job_index = -1
            self.source_path = None
            self.target_path = None
            self.source_password = ""
            self.target_password = ""
            self.src_edit.blockSignals(True)
            self.tgt_edit.blockSignals(True)
            self.out_edit.blockSignals(True)
            self.src_edit.clear()
            self.tgt_edit.clear()
            self.out_edit.clear()
            self.src_edit.blockSignals(False)
            self.tgt_edit.blockSignals(False)
            self.out_edit.blockSignals(False)
            for cat, chk in self.cat_checks.items():
                chk.setText(_CATEGORY_LABELS[cat])
            self._clear_report_view()
            self._update_run_actions()
            return

        self._current_job_index = row
        self.queue_table.blockSignals(True)
        self.queue_table.setCurrentCell(row, 1)
        self.queue_table.blockSignals(False)

        job = self.jobs[row]
        self.source_path = job.source_path
        self.target_path = job.target_path
        self.source_password = job.source_password
        self.target_password = job.target_password
        self.source_is_bundle = job.is_bundle

        self.src_edit.blockSignals(True)
        self.tgt_edit.blockSignals(True)
        self.out_edit.blockSignals(True)
        self.src_edit.setText(str(job.source_path) if job.source_path else "")
        self.tgt_edit.setText(str(job.target_path) if job.target_path else "")
        if job.output_path is not None:
            self.out_edit.setText(str(job.output_path))
        elif job.target_path is not None and not self.chk_in_place.isChecked():
            self.out_edit.setText(str(default_output_path(job.target_path)))
        else:
            self.out_edit.clear()
        self.src_edit.blockSignals(False)
        self.tgt_edit.blockSignals(False)
        self.out_edit.blockSignals(False)

        self.offset_spin.setValue(job.offset)
        self.ranges_edit.setText(job.ranges)

        for cat, chk in self.cat_checks.items():
            chk.setText(_CATEGORY_LABELS[cat])

        if job.report is not None:
            self._render_report(job.report, switch_tab=False)
        else:
            self._clear_report_view()

        if inspect_files:
            if job.source_path is not None and job.source_path.is_file():
                self._start_inspect_source(job.source_path, job.source_password)
            if job.target_path is not None and job.target_path.is_file():
                self._start_inspect_target(job.target_path, job.target_password)

        self._update_run_actions()

    def _add_blank_pair(self) -> None:
        self.jobs.append(BatchJob())
        self._refresh_queue_table()
        self._select_job(len(self.jobs) - 1, inspect_files=False)
        self.src_edit.setFocus()

    def _add_folders_dialog(
        self,
        _checked: bool = False,
        *,
        source_dir: str = "",
        target_dir: str = "",
    ) -> None:
        dlg = FolderPairDialog(
            self,
            source_dir=source_dir or self.settings.last_source_dir,
            target_dir=target_dir or self.settings.last_target_dir,
            output_dir=self.settings.last_output_dir,
            default_mode=self.settings.default_batch_mapping_mode,
        )
        if dlg.exec() != FolderPairDialog.DialogCode.Accepted:
            return
        new_jobs = dlg.discovered_jobs()
        if not new_jobs:
            QMessageBox.information(
                self, "No Matching Pairs", "No matching PDF or bundle pairs were found."
            )
            return
        if dlg.src_dir_edit.text().strip():
            self.settings.last_source_dir = dlg.src_dir_edit.text().strip()
        if dlg.tgt_dir_edit.text().strip():
            self.settings.last_target_dir = dlg.tgt_dir_edit.text().strip()
        if dlg.out_dir_edit.text().strip():
            self.settings.last_output_dir = dlg.out_dir_edit.text().strip()
        self.settings.default_batch_mapping_mode = str(dlg.mode_combo.currentData())

        self.add_jobs(new_jobs)
        self.statusBar().showMessage(f"Added {len(new_jobs)} pair(s) to queue.")

    def add_jobs(self, new_jobs: list[BatchJob]) -> None:
        """Append ``new_jobs`` to the queue and select the first new row if needed."""
        if not new_jobs:
            return
        start_idx = len(self.jobs)
        self.jobs.extend(new_jobs)
        self._refresh_queue_table()
        if self._current_job_index < 0:
            self._select_job(start_idx)

    def _load_manifest_dialog(self) -> None:
        start_dir = self.settings.last_manifest_dir or self.settings.last_source_dir or ""
        fn, _ = QFileDialog.getOpenFileName(
            self, "Load Batch Manifest", start_dir, "JSON Manifest (*.json)"
        )
        if not fn:
            return
        p = Path(fn)
        self.settings.last_manifest_dir = str(p.parent)
        try:
            loaded = load_manifest(p)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Manifest Error", str(exc))
            return
        self.jobs = loaded
        self._current_job_index = -1
        self._refresh_queue_table()
        if self.jobs:
            self._select_job(0)
        else:
            self._select_job(-1, inspect_files=False)
        self.statusBar().showMessage(f"Loaded {len(loaded)} job(s) from {p.name}")

    def _save_manifest_dialog(self) -> None:
        if not self.jobs:
            QMessageBox.information(self, "Save Manifest", "The queue is empty.")
            return
        start_dir = self.settings.last_manifest_dir or self.settings.last_output_dir or ""
        fn, _ = QFileDialog.getSaveFileName(
            self,
            "Save Batch Manifest",
            str(Path(start_dir) / "batch_manifest.json") if start_dir else "batch_manifest.json",
            "JSON Manifest (*.json)",
        )
        if not fn:
            return
        p = Path(fn)
        self.settings.last_manifest_dir = str(p.parent)
        save_manifest(self.jobs, p)
        self.statusBar().showMessage(f"Saved manifest: {p}")

    def _set_batch_output_folder(self) -> None:
        if not self.jobs:
            return
        chosen = QFileDialog.getExistingDirectory(
            self, "Select Output Folder for All Queued Jobs", self.settings.last_output_dir
        )
        if not chosen:
            return
        out_dir = Path(chosen)
        self.settings.last_output_dir = chosen
        for job in self.jobs:
            if job.target_path is not None:
                job.output_path = out_dir / f"{job.target_path.stem}_cloned.pdf"
        self._refresh_queue_table()
        cur = self._current_job()
        if cur is not None and cur.output_path is not None:
            self.out_edit.blockSignals(True)
            self.out_edit.setText(str(cur.output_path))
            self.out_edit.blockSignals(False)

    def _apply_mapping_to_all(self) -> None:
        cur = self._current_job()
        if cur is None or not self.jobs:
            return
        if cur.mapping_mode == BatchMappingMode.CUSTOM:
            QMessageBox.information(
                self,
                "Apply Mapping to All",
                "Select a rule-based mapping (1:1, Offset, Ranges, or Auto-Match) to apply across all jobs.",
            )
            return
        for job in self.jobs:
            if not job.enabled or job is cur:
                continue
            job.mapping_mode = cur.mapping_mode
            job.offset = cur.offset
            job.ranges = cur.ranges
            job.mapping = None
        self._refresh_queue_table()
        self.statusBar().showMessage(
            f"Applied mapping mode '{cur.mapping_summary()}' to all enabled jobs."
        )

    def _remove_selected_job(self) -> None:
        row = self._current_job_index
        if not (0 <= row < len(self.jobs)):
            return
        self.jobs.pop(row)
        self._current_job_index = -1
        self._refresh_queue_table()
        if self.jobs:
            self._select_job(min(row, len(self.jobs) - 1))
        else:
            self._select_job(-1, inspect_files=False)

    def _clear_all_jobs(self) -> None:
        self.jobs.clear()
        self._current_job_index = -1
        self._refresh_queue_table()
        self._select_job(-1, inspect_files=False)

    def _update_run_actions(self) -> None:
        busy = self._active_batch_worker is not None
        enabled_count = sum(
            1
            for j in self.jobs
            if j.enabled and j.source_path is not None and j.target_path is not None
        )
        failed_count = sum(1 for j in self.jobs if j.status == BatchJobStatus.FAILED)
        cur = self._current_job()
        has_sel = cur is not None and cur.source_path is not None and cur.target_path is not None

        self.act_dry_run.setEnabled(not busy and len(self.jobs) > 0)
        self.act_transfer.setEnabled(not busy and len(self.jobs) > 0)
        self.act_transfer.setText(
            f"Run Batch ({enabled_count})" if enabled_count > 1 else "Run Transfer"
        )
        self.act_run_selected.setEnabled(not busy and has_sel)
        self.act_cancel.setEnabled(busy)

        for btn in (
            self.btn_add_pair,
            self.btn_add_folders,
            self.btn_load_manifest,
            self.btn_save_manifest,
            self.btn_set_output_dir,
            self.btn_apply_mapping_all,
            self.btn_remove_job,
            self.btn_clear_jobs,
        ):
            btn.setEnabled(not busy)
        self.btn_retry_failed.setEnabled(not busy and failed_count > 0)

    # ------------------------------------------------------------------
    # Drag & Drop and File Loading
    # ------------------------------------------------------------------

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # type: ignore[override]
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:  # type: ignore[override]
        urls = event.mimeData().urls()
        if not urls:
            return
        paths = [Path(u.toLocalFile()) for u in urls]
        dirs = [p for p in paths if p.is_dir()]
        if len(dirs) >= 2:
            self._add_folders_dialog(source_dir=str(dirs[0]), target_dir=str(dirs[1]))
            return
        if len(dirs) == 1 and not any(p.is_file() for p in paths):
            self._add_folders_dialog(source_dir=str(dirs[0]))
            return

        for p in paths:
            if not p.is_file():
                continue
            lower = p.name.lower()
            if lower.endswith((".pdfclone.zip", ".pdfclone.json", ".xfdf")):
                cur = self._current_job()
                if cur is not None and cur.source_path is not None and cur.target_path is not None:
                    self._add_blank_pair()
                self.load_source(p)
            elif lower.endswith(".pdf"):
                cur = self._current_job()
                if cur is None or cur.source_path is None:
                    self.load_source(p)
                elif cur.target_path is None:
                    self.load_target(p)
                else:
                    self._add_blank_pair()
                    self.load_source(p)

    def _browse_source(self) -> None:
        start_dir = self.settings.last_source_dir or ""
        fn, _ = QFileDialog.getOpenFileName(
            self,
            "Select Source PDF or Portable Bundle",
            start_dir,
            "PDF & Bundles (*.pdf *.pdfclone.zip *.pdfclone.json *.xfdf);;All Files (*.*)",
        )
        if fn:
            self.load_source(Path(fn))

    def _browse_target(self) -> None:
        start_dir = self.settings.last_target_dir or ""
        fn, _ = QFileDialog.getOpenFileName(
            self, "Select Target PDF", start_dir, "PDF Files (*.pdf)"
        )
        if fn:
            self.load_target(Path(fn))

    def _browse_output(self) -> None:
        start_dir = self.settings.last_output_dir or (
            str(self.target_path.parent) if self.target_path else ""
        )
        fn, _ = QFileDialog.getSaveFileName(
            self, "Select Output PDF", start_dir, "PDF Files (*.pdf)"
        )
        if fn:
            self.out_edit.setText(fn)
            self._on_output_edit_finished()
            self.settings.last_output_dir = str(Path(fn).parent)

    def _on_in_place_toggled(self, checked: bool) -> None:
        self.out_edit.setEnabled(not checked)
        if not checked and self.target_path and not self.out_edit.text().strip():
            self.out_edit.setText(str(default_output_path(self.target_path)))
        self._refresh_queue_table()

    def _on_output_edit_finished(self) -> None:
        cur = self._current_job()
        if cur is None:
            return
        cur.output_path = self._parse_path_input(self.out_edit.text())
        self._refresh_queue_row(self._current_job_index)

    @staticmethod
    def _parse_path_input(text: str) -> Path | None:
        cleaned = text.strip()
        if len(cleaned) >= 2 and (
            (cleaned[0] == '"' and cleaned[-1] == '"')
            or (cleaned[0] == "'" and cleaned[-1] == "'")
        ):
            cleaned = cleaned[1:-1].strip()
        if not cleaned:
            return None
        return Path(cleaned).expanduser()

    def _clear_source(self, *, clear_text: bool = False) -> None:
        self._source_load_seq += 1
        self.source_path = None
        self.source_password = ""
        self.source_is_bundle = False
        self.source_info = None
        self.source_bundle = None
        self.mapping = None
        cur = self._current_job()
        if cur is not None:
            cur.source_path = None
            cur.source_password = ""
            cur.mapping = None
            cur.status = BatchJobStatus.PENDING
            cur.report = None
            cur.error = ""
            self._refresh_queue_row(self._current_job_index)
        if clear_text:
            self.src_edit.clear()
        for cat, chk in self.cat_checks.items():
            chk.setText(_CATEGORY_LABELS[cat])
        self.map_table.setRowCount(0)
        self.preview_widget.set_source(None, "", [], [], [], [])
        self._refresh_previews()

    def _clear_target(self, *, clear_text: bool = False) -> None:
        self._target_load_seq += 1
        self.target_path = None
        self.target_password = ""
        self.target_info = None
        cur = self._current_job()
        if cur is not None:
            cur.target_path = None
            cur.target_password = ""
            cur.mapping = None
            cur.status = BatchJobStatus.PENDING
            cur.report = None
            cur.error = ""
            self._refresh_queue_row(self._current_job_index)
        if clear_text:
            self.tgt_edit.clear()
        self.preview_widget.set_target(None, "", [])
        if self._source_page_count() > 0:
            self._rebuild_default_mapping()
        else:
            self.mapping = None
            self.map_table.setRowCount(0)
            self._refresh_previews()

    def _on_source_edit_finished(self) -> None:
        path = self._parse_path_input(self.src_edit.text())
        if path is None:
            if (
                self.source_path is not None
                or self.source_info is not None
                or self.source_bundle is not None
            ):
                self._clear_source(clear_text=False)
                self.statusBar().showMessage("Source cleared.")
            return
        if self.src_edit.text() != str(path):
            self.src_edit.setText(str(path))
        if self.source_path is not None and path == self.source_path:
            return
        if path.is_file():
            self.load_source(path)
        else:
            self._clear_source(clear_text=False)
            self.statusBar().showMessage(f"Source file not found: {path}")

    def _on_target_edit_finished(self) -> None:
        path = self._parse_path_input(self.tgt_edit.text())
        if path is None:
            if self.target_path is not None or self.target_info is not None:
                self._clear_target(clear_text=False)
                self.statusBar().showMessage("Target cleared.")
            return
        if self.tgt_edit.text() != str(path):
            self.tgt_edit.setText(str(path))
        if self.target_path is not None and path == self.target_path:
            return
        if path.is_file():
            self.load_target(path)
        else:
            self._clear_target(clear_text=False)
            self.statusBar().showMessage(f"Target file not found: {path}")

    def _ensure_paths_synced(self, *, need_target: bool, require_inspected: bool = False) -> bool:
        src_path = self._parse_path_input(self.src_edit.text())
        if src_path is None:
            if self.source_path is not None:
                self._clear_source(clear_text=False)
        elif not src_path.is_file():
            self._clear_source(clear_text=False)
            QMessageBox.warning(self, "Invalid Source File", f"Source file not found:\n{src_path}")
            return False
        elif self.source_path != src_path:
            self.load_source(src_path)

        if need_target:
            tgt_path = self._parse_path_input(self.tgt_edit.text())
            if tgt_path is None:
                if self.target_path is not None:
                    self._clear_target(clear_text=False)
            elif not tgt_path.is_file():
                self._clear_target(clear_text=False)
                QMessageBox.warning(self, "Invalid Target File", f"Target file not found:\n{tgt_path}")
                return False
            elif self.target_path != tgt_path:
                self.load_target(tgt_path)

        if require_inspected:
            src_ready = (
                self.source_path is None
                or self.source_info is not None
                or self.source_bundle is not None
            )
            tgt_ready = (
                not need_target
                or self.target_path is None
                or self.target_info is not None
            )
            if not (src_ready and tgt_ready):
                QMessageBox.information(
                    self,
                    "Loading Files",
                    "Still inspecting the selected file(s). Please wait a moment and try again.",
                )
                return False
        return True

    def load_source(self, path: Path, password: str = "") -> None:
        job = self._ensure_current_job()
        job.source_path = path
        job.source_password = password
        job.mapping = None
        job.status = BatchJobStatus.PENDING
        job.report = None
        job.error = ""

        self.source_path = path
        self.source_password = password
        self.source_is_bundle = job.is_bundle
        self.source_info = None
        self.source_bundle = None
        self.src_edit.blockSignals(True)
        self.src_edit.setText(str(path))
        self.src_edit.blockSignals(False)
        self.settings.last_source_dir = str(path.parent)
        self.settings.record_recent("source", str(path))
        self._refresh_queue_row(self._current_job_index)
        self._start_inspect_source(path, password)

    def _start_inspect_source(self, path: Path, password: str) -> None:
        self._source_load_seq += 1
        seq = self._source_load_seq
        w = InspectWorker(path, password=password, parent=self)
        w.finished_ok.connect(lambda payload, s=seq: self._on_source_inspected(payload, seq=s))
        w.failed.connect(lambda exc, s=seq: self._handle_inspect_error("source", path, exc, seq=s))
        self._track_worker(w)
        w.start()

    def load_target(self, path: Path, password: str = "") -> None:
        job = self._ensure_current_job()
        job.target_path = path
        job.target_password = password
        job.mapping = None
        job.status = BatchJobStatus.PENDING
        job.report = None
        job.error = ""

        self.target_path = path
        self.target_password = password
        self.target_info = None
        self.tgt_edit.blockSignals(True)
        self.tgt_edit.setText(str(path))
        self.tgt_edit.blockSignals(False)
        if not self.chk_in_place.isChecked() and job.output_path is None:
            self.out_edit.setText(str(default_output_path(path)))
        self.settings.last_target_dir = str(path.parent)
        self.settings.record_recent("target", str(path))
        self._refresh_queue_row(self._current_job_index)
        self._start_inspect_target(path, password)

    def _start_inspect_target(self, path: Path, password: str) -> None:
        self._target_load_seq += 1
        seq = self._target_load_seq
        w = InspectWorker(path, password=password, parent=self)
        w.finished_ok.connect(lambda payload, s=seq: self._on_target_inspected(payload, seq=s))
        w.failed.connect(lambda exc, s=seq: self._handle_inspect_error("target", path, exc, seq=s))
        self._track_worker(w)
        w.start()

    def _track_worker(self, w: Any) -> None:
        self._active_workers.append(w)
        w.finished.connect(
            lambda: self._active_workers.remove(w) if w in self._active_workers else None
        )

    def _handle_inspect_error(
        self, role: str, path: Path, exc: Exception, *, seq: int | None = None
    ) -> None:
        if seq is not None:
            expected = self._source_load_seq if role == "source" else self._target_load_seq
            if seq != expected:
                return
        if isinstance(exc, (PdfPasswordRequiredError, PdfInvalidPasswordError)):
            msg = (
                f"Enter password for {role} PDF ({path.name}):"
                if isinstance(exc, PdfPasswordRequiredError)
                else f"Invalid password. Re-enter password for {path.name}:"
            )
            pw, ok = QInputDialog.getText(
                self, "Encrypted PDF", msg, QLineEdit.EchoMode.Password
            )
            if ok:
                if role == "source":
                    self.load_source(path, password=pw)
                else:
                    self.load_target(path, password=pw)
            return
        QMessageBox.critical(self, "Error Loading File", str(exc))

    def _on_source_inspected(self, payload: tuple[str, Any], *, seq: int | None = None) -> None:
        if seq is not None and seq != self._source_load_seq:
            return
        kind, data = payload
        if kind == "bundle":
            self.source_is_bundle = True
            self.source_bundle = data
            self.source_info = None
            counts = {
                TransferCategory.OUTLINE: len(data.outline),
                TransferCategory.LINKS: len(data.links),
                TransferCategory.PAGE_LABELS: len(data.page_labels),
                TransferCategory.ANNOTATIONS: len(data.annotations),
                TransferCategory.METADATA: len(data.metadata.docinfo),
            }
            self.preview_widget.set_source(
                None,
                "",
                data.page_geometries,
                data.links,
                data.annotations,
                data.outline,
            )
        else:
            self.source_is_bundle = False
            self.source_bundle = None
            self.source_info = data
            counts = {
                TransferCategory.OUTLINE: data.outline_count,
                TransferCategory.LINKS: data.link_count,
                TransferCategory.PAGE_LABELS: data.page_label_rules,
                TransferCategory.ANNOTATIONS: data.annotation_count,
                TransferCategory.METADATA: 1 if data.has_metadata else 0,
            }
            self.preview_widget.set_source(
                data.path,
                self.source_password,
                data.page_geometries,
                data.links,
                data.annotations,
                data.outline,
            )

        for cat, chk in self.cat_checks.items():
            chk.setText(f"{_CATEGORY_LABELS[cat]} ({counts[cat]})")

        self._sync_mapping_after_inspect()
        self.statusBar().showMessage(f"Loaded source: {self.source_path}")

    def _on_target_inspected(self, payload: tuple[str, Any], *, seq: int | None = None) -> None:
        if seq is not None and seq != self._target_load_seq:
            return
        _, info = payload
        self.target_info = info
        self.preview_widget.set_target(
            info.path, self.target_password, info.page_geometries
        )
        self._sync_mapping_after_inspect()
        self.statusBar().showMessage(f"Loaded target: {info.path} ({info.page_count} pages)")

    def _sync_mapping_after_inspect(self) -> None:
        cur = self._current_job()
        if cur is not None and cur.mapping is not None:
            self.mapping = cur.mapping
            self._populate_mapping_table()
            self._refresh_previews()
            return
        sc = self._source_page_count()
        if sc <= 0:
            return
        tc = self.target_info.page_count if self.target_info else sc
        if cur is not None and cur.mapping_mode == BatchMappingMode.OFFSET:
            self.mapping = build_offset_mapping(sc, tc, cur.offset)
            self._populate_mapping_table()
            self._refresh_previews()
        elif cur is not None and cur.mapping_mode == BatchMappingMode.RANGES and cur.ranges:
            try:
                self.mapping = parse_range_rules(cur.ranges, sc, tc)
            except ValueError:
                self.mapping = build_identity_mapping(sc, tc)
            self._populate_mapping_table()
            self._refresh_previews()
        else:
            self._rebuild_default_mapping()

    # ------------------------------------------------------------------
    # Mapping Table & Operations
    # ------------------------------------------------------------------

    def _source_page_count(self) -> int:
        if self.source_info:
            return self.source_info.page_count
        if self.source_bundle:
            return max(self.source_bundle.page_count, len(self.source_bundle.page_geometries))
        return 0

    def _source_labels(self) -> list[str]:
        if self.source_info:
            return self.source_info.sample_page_labels
        if self.source_bundle:
            return expand_page_labels(self.source_bundle.page_labels, self._source_page_count())
        return []

    def _rebuild_default_mapping(self) -> None:
        sc = self._source_page_count()
        tc = self.target_info.page_count if self.target_info else sc
        if sc <= 0:
            return
        self.mapping = build_identity_mapping(sc, tc)
        self._populate_mapping_table()
        self._refresh_previews()

    def _populate_mapping_table(self) -> None:
        if self.mapping is None:
            return
        src_labels = self._source_labels()
        tgt_labels = self.target_info.sample_page_labels if self.target_info else []

        self.map_table.blockSignals(True)
        self.map_table.setRowCount(len(self.mapping.entries))
        for row, entry in enumerate(self.mapping.entries):
            s_item = QTableWidgetItem(str(entry.source_page + 1))
            s_item.setFlags(s_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            sl_item = QTableWidgetItem(
                src_labels[entry.source_page] if entry.source_page < len(src_labels) else ""
            )
            sl_item.setFlags(sl_item.flags() & ~Qt.ItemFlag.ItemIsEditable)

            t_str = str(entry.target_page + 1) if entry.target_page is not None else ""
            t_item = QTableWidgetItem(t_str)

            tl_str = (
                tgt_labels[entry.target_page]
                if entry.target_page is not None and entry.target_page < len(tgt_labels)
                else ""
            )
            tl_item = QTableWidgetItem(tl_str)
            tl_item.setFlags(tl_item.flags() & ~Qt.ItemFlag.ItemIsEditable)

            c_item = QTableWidgetItem(f"{entry.confidence:.2f}")
            c_item.setFlags(c_item.flags() & ~Qt.ItemFlag.ItemIsEditable)

            m_item = QTableWidgetItem(entry.method)
            m_item.setFlags(m_item.flags() & ~Qt.ItemFlag.ItemIsEditable)

            self.map_table.setItem(row, 0, s_item)
            self.map_table.setItem(row, 1, sl_item)
            self.map_table.setItem(row, 2, t_item)
            self.map_table.setItem(row, 3, tl_item)
            self.map_table.setItem(row, 4, c_item)
            self.map_table.setItem(row, 5, m_item)
        self.map_table.blockSignals(False)

    def _on_map_cell_changed(self, row: int, col: int) -> None:
        if col != 2 or self.mapping is None:
            return
        item = self.map_table.item(row, col)
        if item is None:
            return
        txt = item.text().strip()
        if not txt:
            self.mapping.set_mapping(row, None, method="manual", confidence=0.0, pinned=True)
        else:
            try:
                tgt_1 = int(txt)
                tc = self.target_info.page_count if self.target_info else self.mapping.target_page_count
                if not (1 <= tgt_1 <= tc):
                    raise ValueError(f"Page must be between 1 and {tc}")
                self.mapping.set_mapping(row, tgt_1 - 1, method="manual", confidence=1.0, pinned=True)
            except ValueError as exc:
                QMessageBox.warning(self, "Invalid Page", str(exc))
                self._populate_mapping_table()
                return
        cur = self._current_job()
        if cur is not None:
            cur.mapping_mode = BatchMappingMode.CUSTOM
            cur.mapping = self.mapping
            self._refresh_queue_row(self._current_job_index)
        self._populate_mapping_table()
        self._refresh_previews()

    def _on_map_row_double_clicked(self, row: int, _col: int) -> None:
        self.preview_widget.jump_to_source_page(row)
        self.tabs.setCurrentIndex(1)

    def _apply_identity_mapping(self) -> None:
        cur = self._current_job()
        if cur is not None:
            cur.mapping_mode = BatchMappingMode.IDENTITY
            cur.offset = 0
            cur.ranges = ""
            cur.mapping = None
            self._refresh_queue_row(self._current_job_index)
        self._rebuild_default_mapping()

    def _apply_offset_mapping(self) -> None:
        sc = self._source_page_count()
        tc = self.target_info.page_count if self.target_info else sc
        offset_val = self.offset_spin.value()
        cur = self._current_job()
        if cur is not None:
            cur.mapping_mode = BatchMappingMode.OFFSET
            cur.offset = offset_val
            cur.mapping = None
            self._refresh_queue_row(self._current_job_index)
        if sc <= 0:
            return
        self.mapping = build_offset_mapping(sc, tc, offset_val)
        self._populate_mapping_table()
        self._refresh_previews()

    def _apply_range_mapping(self) -> None:
        sc = self._source_page_count()
        tc = self.target_info.page_count if self.target_info else sc
        ranges_txt = self.ranges_edit.text().strip()
        if sc <= 0:
            cur = self._current_job()
            if cur is not None and ranges_txt:
                cur.mapping_mode = BatchMappingMode.RANGES
                cur.ranges = ranges_txt
                cur.mapping = None
                self._refresh_queue_row(self._current_job_index)
            return
        try:
            self.mapping = parse_range_rules(ranges_txt, sc, tc)
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid Range Rules", str(exc))
            return
        cur = self._current_job()
        if cur is not None:
            cur.mapping_mode = BatchMappingMode.RANGES
            cur.ranges = ranges_txt
            cur.mapping = None
            self._refresh_queue_row(self._current_job_index)
        self._populate_mapping_table()
        self._refresh_previews()

    def _run_auto_match(self) -> None:
        if not self._ensure_paths_synced(need_target=True, require_inspected=True):
            return
        if self.source_is_bundle or self.source_path is None or self.target_path is None:
            QMessageBox.information(
                self, "Auto-Match", "Auto-Match requires both a Source PDF and a Target PDF."
            )
            return
        job_ref = self._current_job()
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 100)
        self.btn_auto_match.setEnabled(False)

        w = AutoMatchWorker(
            self.source_path,
            self.target_path,
            self.source_password,
            self.target_password,
            parent=self,
        )
        w.progress.connect(self._on_match_progress)
        w.finished_ok.connect(lambda mapping, jr=job_ref: self._on_match_finished(mapping, jr))
        w.failed.connect(self._on_match_failed)
        self._track_worker(w)
        w.start()

    def _on_match_progress(self, cur: int, tot: int, msg: str) -> None:
        if tot > 0:
            self.progress_bar.setValue(int((cur / tot) * 100))
        self.statusBar().showMessage(msg)

    def _on_match_finished(self, mapping: PageMapping, job_ref: BatchJob | None = None) -> None:
        self.progress_bar.setVisible(False)
        self.btn_auto_match.setEnabled(True)
        if job_ref is not None:
            job_ref.mapping_mode = BatchMappingMode.AUTO_MATCH
            job_ref.mapping = mapping
            if job_ref in self.jobs:
                self._refresh_queue_row(self.jobs.index(job_ref))
        if job_ref is None or job_ref is self._current_job():
            self.mapping = mapping
            self._populate_mapping_table()
            self._refresh_previews()
        self.statusBar().showMessage(
            f"Auto-Match complete: {mapping.mapped_count()}/{mapping.source_page_count} mapped."
        )

    def _on_match_failed(self, exc: Exception) -> None:
        self.progress_bar.setVisible(False)
        self.btn_auto_match.setEnabled(True)
        QMessageBox.critical(self, "Auto-Match Failed", str(exc))

    def _save_mapping_dialog(self) -> None:
        if self.mapping is None:
            return
        fn, _ = QFileDialog.getSaveFileName(self, "Save Mapping JSON", "", "JSON (*.json)")
        if fn:
            save_mapping_file(self.mapping, Path(fn))

    def _load_mapping_dialog(self) -> None:
        fn, _ = QFileDialog.getOpenFileName(self, "Load Mapping JSON", "", "JSON (*.json)")
        if fn:
            self.mapping = load_mapping_file(Path(fn))
            cur = self._current_job()
            if cur is not None:
                cur.mapping_mode = BatchMappingMode.CUSTOM
                cur.mapping = self.mapping
                self._refresh_queue_row(self._current_job_index)
            self._populate_mapping_table()
            self._refresh_previews()

    # ------------------------------------------------------------------
    # Alignment & Previews
    # ------------------------------------------------------------------

    def _current_alignment_mode(self) -> AlignmentMode:
        return AlignmentMode(str(self.align_combo.currentData()))

    def _on_alignment_changed(self) -> None:
        self._refresh_previews()

    def _run_align_page(self, src_idx: int, tgt_idx: int) -> None:
        if self.source_is_bundle or self.source_path is None or self.target_path is None:
            return
        w = AlignPageWorker(
            self.source_path,
            self.target_path,
            src_idx,
            tgt_idx,
            self.source_password,
            self.target_password,
            parent=self,
        )
        w.finished_ok.connect(self._on_page_aligned)
        w.failed.connect(lambda exc: QMessageBox.warning(self, "Align Failed", str(exc)))
        self._track_worker(w)
        w.start()

    def _on_page_aligned(self, src_idx: int, vt: VisualTransform) -> None:
        if self.mapping is None:
            return
        entry = self.mapping.get_entry(src_idx)
        if entry is not None:
            entry.visual_transform = vt
        cur = self._current_job()
        if cur is not None:
            cur.mapping_mode = BatchMappingMode.CUSTOM
            cur.mapping = self.mapping
            self._refresh_queue_row(self._current_job_index)
        idx = self.align_combo.findData(AlignmentMode.CONTENT_AWARE.value)
        if idx >= 0:
            self.align_combo.setCurrentIndex(idx)
        self.preview_widget.set_mapping(self.mapping, self._current_alignment_mode())
        self.statusBar().showMessage(
            f"Aligned page {src_idx + 1}: sx={vt.sx:.3f}, sy={vt.sy:.3f}, tx={vt.tx:.3f}, ty={vt.ty:.3f}"
        )

    def _on_nudge_changed(self, src_idx: int, vt: VisualTransform, apply_all: bool) -> None:
        if self.mapping is None:
            return
        if apply_all:
            for e in self.mapping.entries:
                if e.target_page is not None:
                    e.visual_transform = VisualTransform(vt.sx, vt.sy, vt.tx, vt.ty, vt.quality)
        else:
            entry = self.mapping.get_entry(src_idx)
            if entry is not None:
                entry.visual_transform = vt
        cur = self._current_job()
        if cur is not None:
            cur.mapping_mode = BatchMappingMode.CUSTOM
            cur.mapping = self.mapping
            self._refresh_queue_row(self._current_job_index)

    def _refresh_previews(self) -> None:
        self.preview_widget.set_mapping(self.mapping, self._current_alignment_mode())
        self._refresh_outline_and_labels_preview()

    def _refresh_outline_and_labels_preview(self) -> None:
        self.outline_tree.clear()
        self.labels_table.setRowCount(0)
        if self.mapping is None:
            return

        outline = (
            self.source_bundle.outline
            if self.source_bundle
            else (self.source_info.outline if self.source_info else [])
        )

        def _add_nodes(nodes: list[OutlineNode], parent_item: QTreeWidgetItem | None) -> None:
            for n in nodes:
                src_p = "-"
                tgt_p = "-"
                unmapped = False
                if n.dest and n.dest.dest_type == "goto" and n.dest.page_index is not None:
                    src_p = str(n.dest.page_index + 1)
                    mapped = self.mapping.map_page(n.dest.page_index) if self.mapping else None
                    if mapped is None:
                        tgt_p = "UNMAPPED"
                        unmapped = True
                    else:
                        tgt_p = str(mapped + 1)
                elif n.dest and n.dest.dest_type == "uri":
                    tgt_p = n.dest.uri or "URI"

                item = QTreeWidgetItem([n.title, src_p, tgt_p])
                if unmapped:
                    item.setForeground(2, QColor(200, 40, 40))
                if parent_item is None:
                    self.outline_tree.addTopLevelItem(item)
                else:
                    parent_item.addChild(item)
                _add_nodes(n.children, item)

        _add_nodes(outline, None)
        self.outline_tree.expandAll()

        # Page labels preview
        src_rules: list[PageLabelRule] = (
            self.source_bundle.page_labels
            if self.source_bundle
            else (self.source_info.page_labels if self.source_info else [])
        )
        tgt_rules: list[PageLabelRule] = (
            self.target_info.page_labels if self.target_info else []
        )
        tc = self.target_info.page_count if self.target_info else self._source_page_count()
        policy = MergePolicy(self.cat_policies[TransferCategory.PAGE_LABELS].currentText())
        if not self.cat_checks[TransferCategory.PAGE_LABELS].isChecked():
            policy = MergePolicy.SKIP
        res_rules = preview_remapped_page_labels(
            src_rules, self._source_page_count(), tgt_rules, tc, self.mapping, policy
        )
        expanded = expand_page_labels(res_rules, min(tc, 200))
        self.labels_table.setRowCount(len(expanded))
        for i, lbl in enumerate(expanded):
            self.labels_table.setItem(i, 0, QTableWidgetItem(str(i + 1)))
            self.labels_table.setItem(i, 1, QTableWidgetItem(lbl))

    # ------------------------------------------------------------------
    # Transfer, Batch Execution & Export Actions
    # ------------------------------------------------------------------

    def _build_options(self, *, dry_run: bool) -> TransferOptions:
        cats = {c for c, chk in self.cat_checks.items() if chk.isChecked()}
        policies = {c: MergePolicy(cmb.currentText()) for c, cmb in self.cat_policies.items()}
        return TransferOptions(
            categories=cats,
            merge_policies=policies,
            alignment_mode=self._current_alignment_mode(),
            unmapped_policy=UnmappedPolicy(str(self.unmapped_combo.currentData())),
            in_place=self.chk_in_place.isChecked(),
            dry_run=dry_run,
        )

    def _run_transfer(
        self,
        *,
        dry_run: bool,
        selected_only: bool = False,
        retry_failed_only: bool = False,
    ) -> None:
        if self._active_batch_worker is not None:
            return

        cur = self._current_job()
        if cur is not None:
            if not self._ensure_paths_synced(need_target=True, require_inspected=False):
                return
            if not self.chk_in_place.isChecked():
                cur.output_path = self._parse_path_input(self.out_edit.text())
            if self.mapping is not None and cur.mapping is None and cur.mapping_mode == BatchMappingMode.IDENTITY:
                cur.mapping = self.mapping

        indexed_jobs: list[tuple[int, BatchJob]] = []
        if selected_only:
            if cur is None or cur.source_path is None or cur.target_path is None:
                QMessageBox.information(
                    self, "Missing Files", "Please select a job with both Source and Target files."
                )
                return
            indexed_jobs = [(self._current_job_index, cur)]
        elif retry_failed_only:
            indexed_jobs = [
                (i, j)
                for i, j in enumerate(self.jobs)
                if j.status == BatchJobStatus.FAILED
                and j.source_path is not None
                and j.target_path is not None
            ]
        else:
            indexed_jobs = [
                (i, j)
                for i, j in enumerate(self.jobs)
                if j.enabled and j.source_path is not None and j.target_path is not None
            ]

        if not indexed_jobs:
            QMessageBox.information(
                self,
                "No Runnable Jobs",
                "Add at least one enabled pair with both Source and Target files.",
            )
            return

        # Release open PyMuPDF preview handles before modifying/replacing target PDFs on Windows
        self.preview_widget.close_docs()

        opts = self._build_options(dry_run=dry_run)
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, max(len(indexed_jobs), 1))
        self.progress_bar.setValue(0)
        self.statusBar().showMessage(
            f"Running {'dry-run' if dry_run else 'transfer'} for {len(indexed_jobs)} job(s)..."
        )

        w = BatchTransferWorker(indexed_jobs, opts, parent=self)
        w.job_started.connect(self._on_batch_job_started)
        w.job_progress.connect(self._on_batch_job_progress)
        w.job_finished.connect(self._on_batch_job_finished)
        w.batch_finished.connect(self._on_batch_finished)
        self._active_batch_worker = w
        self._track_worker(w)
        self._update_run_actions()
        w.start()

    def _cancel_batch(self) -> None:
        if self._active_batch_worker is not None:
            self._active_batch_worker.request_cancel()
            self.act_cancel.setEnabled(False)
            self.statusBar().showMessage("Cancelling batch after current job...")

    def _on_batch_job_started(self, row_idx: int) -> None:
        self._refresh_queue_row(row_idx)
        job = self.jobs[row_idx]
        name = job.target_path.name if job.target_path else f"Job {row_idx + 1}"
        self.statusBar().showMessage(f"Processing {name}...")

    def _on_batch_job_progress(self, row_idx: int, cur: int, tot: int, msg: str) -> None:
        job = self.jobs[row_idx]
        prefix = f"[{job.target_path.name}] " if job.target_path else ""
        self.statusBar().showMessage(f"{prefix}{msg}")

    def _on_batch_job_finished(self, row_idx: int, result: BatchJobResult) -> None:
        self._refresh_queue_row(row_idx)
        self.progress_bar.setValue(self.progress_bar.value() + 1)
        if row_idx == self._current_job_index and result.report is not None:
            self._render_report(result.report, switch_tab=False)

    def _on_batch_finished(self, results: list[tuple[int, BatchJobResult]]) -> None:
        self._active_batch_worker = None
        self.progress_bar.setVisible(False)
        self._update_run_actions()

        # Re-open preview docs for the currently selected job if still present
        cur = self._current_job()
        if cur is not None:
            if cur.source_path is not None and cur.source_path.is_file() and self.source_info is not None:
                self.preview_widget.set_source(
                    cur.source_path,
                    cur.source_password,
                    self.source_info.page_geometries,
                    self.source_info.links,
                    self.source_info.annotations,
                    self.source_info.outline,
                )
            if cur.target_path is not None and cur.target_path.is_file() and self.target_info is not None:
                self.preview_widget.set_target(
                    cur.target_path,
                    cur.target_password,
                    self.target_info.page_geometries,
                )
            self.preview_widget.set_mapping(self.mapping, self._current_alignment_mode())

        if len(results) == 1:
            _row_idx, res = results[0]
            if res.ok and res.report is not None:
                self._render_report(res.report, switch_tab=True)
                self.statusBar().showMessage(
                    "Dry run complete." if res.report.dry_run else f"Saved: {res.report.output_path}"
                )
            else:
                err_msg = str(res.error or "Cancelled")
                self.log_text.setPlainText(f"FAILED: {err_msg}")
                self.tabs.setCurrentIndex(3)
                QMessageBox.critical(self, "Transfer Failed", err_msg)
            return

        succeeded = sum(1 for _, r in results if r.ok)
        failed = sum(1 for _, r in results if r.error is not None)
        cancelled = sum(1 for _, r in results if r.cancelled)

        lines = [
            f"Batch Summary: {succeeded} succeeded, {failed} failed, {cancelled} cancelled",
            "-" * 60,
        ]
        for _row_idx, res in results:
            tgt = res.job.target_path.name if res.job.target_path else "?"
            if res.ok and res.report is not None:
                mode = "DRY RUN" if res.report.dry_run else "SAVED"
                lines.append(f"[OK - {mode}] {tgt} -> {res.report.output_path}")
            elif res.cancelled:
                lines.append(f"[CANCELLED] {tgt}")
            else:
                lines.append(f"[FAILED] {tgt}: {res.error}")

        self.log_text.setPlainText("\n".join(lines))
        self.tabs.setCurrentIndex(3)
        self.statusBar().showMessage(
            f"Batch complete: {succeeded} succeeded, {failed} failed, {cancelled} cancelled."
        )

    def _clear_report_view(self) -> None:
        self.report_table.setRowCount(0)
        self.log_text.clear()

    def _render_report(self, report: TransferReport, *, switch_tab: bool = True) -> None:
        rows = [
            (cat, report.stats[cat])
            for cat in TransferCategory
            if cat in report.stats
        ]
        self.report_table.setRowCount(len(rows))
        for r, (cat, st) in enumerate(rows):
            self.report_table.setItem(r, 0, QTableWidgetItem(cat.value))
            self.report_table.setItem(r, 1, QTableWidgetItem(str(st.added)))
            self.report_table.setItem(r, 2, QTableWidgetItem(str(st.replaced)))
            self.report_table.setItem(r, 3, QTableWidgetItem(str(st.merged_existing)))
            self.report_table.setItem(r, 4, QTableWidgetItem(str(st.skipped_duplicate)))
            self.report_table.setItem(r, 5, QTableWidgetItem(str(st.skipped_unmapped)))
            self.report_table.setItem(r, 6, QTableWidgetItem(str(st.snapped_unmapped)))

        lines = [
            f"Mode: {'DRY RUN' if report.dry_run else 'SAVED'}",
            f"Mapped pages: {report.mapped_pages}, Unmapped pages: {report.unmapped_pages}",
            f"Output: {report.output_path}",
        ]
        if report.backup_path:
            lines.append(f"Backup: {report.backup_path}")
        for w in report.warnings:
            lines.append(f"WARNING: {w}")
        self.log_text.setPlainText("\n".join(lines))
        if switch_tab:
            self.tabs.setCurrentIndex(3)

    def _export_bundle_dialog(self) -> None:
        if not self._ensure_paths_synced(need_target=False, require_inspected=True):
            return
        if self.source_path is None or self.source_is_bundle:
            QMessageBox.information(
                self, "Export Bundle", "Select a Source PDF first to export its customizations."
            )
            return
        start_dir = self.settings.last_bundle_dir or str(self.source_path.parent)
        default_name = str(Path(start_dir) / f"{self.source_path.stem}.pdfclone.zip")
        fn, _ = QFileDialog.getSaveFileName(
            self,
            "Export Portable Bundle",
            default_name,
            "Lossless Bundle (*.pdfclone.zip);;JSON Bundle (*.pdfclone.json);;XFDF Comments (*.xfdf)",
        )
        if not fn:
            return
        out = Path(fn)
        self.settings.last_bundle_dir = str(out.parent)
        cats = {c for c, chk in self.cat_checks.items() if chk.isChecked()}
        w = ExportWorker(self.source_path, out, cats, self.source_password, parent=self)
        w.finished_ok.connect(
            lambda p: QMessageBox.information(self, "Export Complete", f"Saved bundle:\n{p}")
        )
        w.failed.connect(lambda exc: QMessageBox.critical(self, "Export Failed", str(exc)))
        self._track_worker(w)
        w.start()

    def _open_output_folder(self) -> None:
        parsed = self._parse_path_input(self.out_edit.text())
        folder = parsed.parent if parsed else (self.target_path.parent if self.target_path else None)
        if folder and folder.exists():
            if os.name == "nt":
                os.startfile(str(folder))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(folder)])
