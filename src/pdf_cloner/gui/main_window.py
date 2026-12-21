"""Main PySide6 application window for PDF Annotation Cloner (unified single & batch queue)."""

from __future__ import annotations

import base64
import os
import subprocess
from pathlib import Path
from typing import Any

from PySide6.QtCore import QByteArray, QItemSelectionModel, QPoint, Qt, Signal
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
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
    FolderPairScan,
    PdfInspection,
    build_auto_paired_slots,
    classify_file_pair,
    collect_dropped_files,
    is_supported_source_file,
    is_supported_target_file,
    load_manifest,
    load_mapping_file,
    norm_path_key,
    save_manifest,
    save_mapping_file,
)
from pdf_cloner.extractors import expand_page_labels
from pdf_cloner.gui.dialogs import FolderPairDialog
from pdf_cloner.gui.preview_widget import SideBySidePreviewWidget
from pdf_cloner.gui.resources import load_app_icon
from pdf_cloner.gui.widgets import (
    SLOT_INDEX_ROLE,
    CollapsibleSection,
    DropGroupBox,
    FilePoolTable,
    FlowBar,
    QueueTableWidget,
    apply_header_widths,
    configure_interactive_header,
    extract_paths_from_mime,
    get_header_widths,
    has_external_paths_in_mime,
)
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
    PairMatchKind,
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
    TransferCategory.LINKS: "Links (Internal && URI)",
    TransferCategory.PAGE_LABELS: "Page Labels",
    TransferCategory.ANNOTATIONS: "Comments && Annotations",
    TransferCategory.METADATA: "Metadata && Viewer Settings",
}

_CATEGORY_SHORT_LABELS = {
    TransferCategory.OUTLINE: "Outline",
    TransferCategory.LINKS: "Links",
    TransferCategory.PAGE_LABELS: "Labels",
    TransferCategory.ANNOTATIONS: "Annotations",
    TransferCategory.METADATA: "Metadata",
}

_STATUS_DISPLAY = {
    BatchJobStatus.PENDING: ("Pending", None),
    BatchJobStatus.RUNNING: ("Running...", QColor(25, 118, 210)),
    BatchJobStatus.DONE: ("Done", QColor(46, 125, 50)),
    BatchJobStatus.DRY_RUN_OK: ("Dry Run OK", QColor(46, 125, 50)),
    BatchJobStatus.FAILED: ("Failed", QColor(200, 40, 40)),
    BatchJobStatus.CANCELLED: ("Cancelled", QColor(230, 120, 20)),
}

_MATCH_KIND_COLORS = {
    PairMatchKind.EXACT: QColor(46, 125, 50),
    PairMatchKind.NORMALIZED: QColor(0, 121, 107),
    PairMatchKind.FUZZY: QColor(198, 124, 0),
    PairMatchKind.MANUAL: QColor(21, 101, 192),
    PairMatchKind.UNPAIRED: QColor(130, 130, 130),
}

_TABLE_SELECTION_STYLESHEET = """
QTableView, QTreeView {
    outline: 0;
    selection-background-color: #1f6feb;
    selection-color: #ffffff;
}
QTableView::item:selected,
QTreeView::item:selected {
    background-color: #1f6feb;
    color: #ffffff;
}
QTableView::item:selected:!active,
QTreeView::item:selected:!active {
    background-color: #1c56a8;
    color: #ffffff;
}
QTableView::item:selected:hover,
QTreeView::item:selected:hover {
    background-color: #2c7df7;
    color: #ffffff;
}
QTableView::item:hover:!selected,
QTreeView::item:hover:!selected {
    background-color: rgba(31, 111, 235, 38);
}
QTreeView::branch:selected {
    background-color: #1f6feb;
}
QTreeView::branch:selected:!active {
    background-color: #1c56a8;
}
"""


class FileDropLineEdit(QLineEdit):
    """Editable QLineEdit that intercepts single or multi-file/folder drops."""

    file_dropped = Signal(Path)
    paths_dropped = Signal(list)  # list[Path]

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # type: ignore[override]
        if has_external_paths_in_mime(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # type: ignore[override]
        paths = extract_paths_from_mime(event.mimeData())
        if paths:
            if len(paths) == 1 and paths[0].is_file():
                self.file_dropped.emit(paths[0])
            else:
                self.paths_dropped.emit(paths)
            event.acceptProposedAction()
            return
        super().dropEvent(event)


class MainWindow(QMainWindow):
    """Portable PDF Annotation Cloner main window with Source/Target pools and batch queue."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"PDF Annotation Cloner v{__version__} (Portable)")
        icon = load_app_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)
        self.resize(1380, 880)
        self.setAcceptDrops(True)
        self.setStyleSheet(_TABLE_SELECTION_STYLESHEET)

        self.settings = PortableSettings.load()

        # Side-by-side 1-to-1 file slots (None = blank spacer slot) & paired queue state
        self.source_slots: list[Path | None] = []
        self.target_slots: list[Path | None] = []
        self._pinned_pairs: set[tuple[str, str]] = set()
        self._syncing_scroll: bool = False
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
        self._update_settings_summary()
        self._refresh_all_file_views()
        self._update_run_actions()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        toolbar = QToolBar("Main Toolbar")
        toolbar.setMovable(False)
        self.addToolBar(toolbar)

        self.act_dry_run = toolbar.addAction("Dry Run")
        self.act_dry_run.setToolTip(
            "Preview transfer results without modifying any PDF files (runs all checked pairs in the queue)."
        )
        self.act_dry_run.triggered.connect(lambda: self._run_transfer(dry_run=True))

        self.act_transfer = toolbar.addAction("Run Transfer")
        self.act_transfer.setToolTip(
            "Run transfer for all checked pairs in the Paired Transfer Queue (Run column)."
        )
        self.act_transfer.triggered.connect(lambda: self._run_transfer(dry_run=False))

        self.act_run_selected = toolbar.addAction("Run Selected")
        self.act_run_selected.setToolTip(
            "Run transfer for only the highlighted row(s) in the Paired Transfer Queue (ignores Run checkboxes)."
        )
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
        main_layout.setContentsMargins(6, 6, 6, 6)

        # Primary Horizontal Split: Left = File Pools & Paired Queue | Right = Settings & Workspace
        self.main_hsplitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_hsplitter.setChildrenCollapsible(False)
        main_layout.addWidget(self.main_hsplitter, 1)

        left_pane = self._build_left_file_pane()
        right_pane = self._build_right_workspace_pane()

        self.main_hsplitter.addWidget(left_pane)
        self.main_hsplitter.addWidget(right_pane)
        self.main_hsplitter.setSizes([580, 780])

        self.statusBar().setMinimumWidth(0)
        self.statusBar().setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.statusBar().showMessage("Ready — portable config stored in ./config/settings.json")

    @property
    def source_files(self) -> list[Path]:
        """Non-empty Source file paths in current slot order."""
        return [p for p in self.source_slots if p is not None]

    @property
    def target_files(self) -> list[Path]:
        """Non-empty Target file paths in current slot order."""
        return [p for p in self.target_slots if p is not None]

    def _build_left_file_pane(self) -> QWidget:
        pane = QWidget()
        pane.setMinimumWidth(260)
        layout = QVBoxLayout(pane)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        # Top filter & drop-recursion bar (wraps cleanly when pane is narrow)
        filter_row = FlowBar(margin=0, h_spacing=6, v_spacing=4)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter files or pairs...")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setMinimumWidth(130)
        self.filter_edit.setMaximumWidth(240)
        self.filter_edit.textChanged.connect(self._apply_filters)
        filter_row.addWidget(self.filter_edit)

        self.chk_unpaired_only = QCheckBox("Unpaired Only")
        self.chk_unpaired_only.toggled.connect(self._apply_filters)
        filter_row.addWidget(self.chk_unpaired_only)

        self.chk_recursive_drop = QCheckBox("Include Subfolders")
        self.chk_recursive_drop.setChecked(True)
        self.chk_recursive_drop.setToolTip(
            "When dropping folders into Source or Target boxes, also scan nested subfolders."
        )
        filter_row.addWidget(self.chk_recursive_drop)
        layout.addWidget(filter_row)

        # Vertical splitter: Top = side-by-side Source & Target boxes | Bottom = Paired Queue
        self.left_vsplitter = QSplitter(Qt.Orientation.Vertical)
        self.left_vsplitter.setChildrenCollapsible(False)
        layout.addWidget(self.left_vsplitter, 1)

        self.top_hsplitter = QSplitter(Qt.Orientation.Horizontal)
        self.top_hsplitter.setChildrenCollapsible(False)

        # 1a. Left Box: Source Files
        self.source_box = DropGroupBox("Source Files (0)")
        self.source_box.setMinimumWidth(120)
        self.source_box.files_dropped.connect(lambda paths: self.add_source_files(paths))
        src_layout = QVBoxLayout(self.source_box)
        src_layout.setContentsMargins(5, 5, 5, 5)
        src_layout.setSpacing(4)

        src_bar = FlowBar(margin=0, h_spacing=3, v_spacing=3)
        self.btn_add_src_files = QPushButton("+ Files")
        self.btn_add_src_files.setToolTip("Add Source PDFs or Portable Bundles...")
        self.btn_add_src_files.clicked.connect(self._browse_add_source_files)
        src_bar.addWidget(self.btn_add_src_files)

        self.btn_add_src_folder = QPushButton("+ Folder")
        self.btn_add_src_folder.setToolTip("Add Source Folder...")
        self.btn_add_src_folder.clicked.connect(self._browse_add_source_folder)
        src_bar.addWidget(self.btn_add_src_folder)

        self.btn_src_up = QPushButton("▲")
        self.btn_src_up.setMaximumWidth(28)
        self.btn_src_up.setToolTip("Move selected Source row(s) up (Alt+Up)")
        self.btn_src_up.clicked.connect(lambda: self._move_selected_slots("source", -1))
        src_bar.addWidget(self.btn_src_up)

        self.btn_src_down = QPushButton("▼")
        self.btn_src_down.setMaximumWidth(28)
        self.btn_src_down.setToolTip("Move selected Source row(s) down (Alt+Down)")
        self.btn_src_down.clicked.connect(lambda: self._move_selected_slots("source", 1))
        src_bar.addWidget(self.btn_src_down)

        self.btn_remove_src = QPushButton("Remove")
        self.btn_remove_src.setToolTip("Remove selected Source file(s), leaving blank slot(s) (Delete)")
        self.btn_remove_src.clicked.connect(self._remove_selected_source_files)
        src_bar.addWidget(self.btn_remove_src)

        self.btn_clear_src = QPushButton("Clear")
        self.btn_clear_src.clicked.connect(self._clear_source_files)
        src_bar.addWidget(self.btn_clear_src)
        src_layout.addWidget(src_bar)

        self.source_pool_table = FilePoolTable(
            "source",
            "Drop Source PDFs, Bundles, or Folders here\n(Drag rows to reorder 1:1 pairing)",
        )
        self.source_pool_table.setMinimumWidth(100)
        self.source_pool_table.files_dropped.connect(
            lambda paths, slot: self.add_source_files(paths, drop_slot=slot)
        )
        self.source_pool_table.rows_reordered.connect(
            lambda slots, ins: self._reorder_slots("source", slots, ins)
        )
        self.source_pool_table.cross_box_dropped.connect(
            lambda other_slot, own_slot: self._on_cross_box_drop("target", other_slot, own_slot)
        )
        self.source_pool_table.delete_requested.connect(self._remove_selected_source_files)
        self.source_pool_table.move_up_requested.connect(
            lambda: self._move_selected_slots("source", -1)
        )
        self.source_pool_table.move_down_requested.connect(
            lambda: self._move_selected_slots("source", 1)
        )
        self.source_pool_table.customContextMenuRequested.connect(
            self._show_source_pool_context_menu
        )
        self.source_pool_table.itemSelectionChanged.connect(self._update_pairing_buttons)
        self.source_pool_table.cellDoubleClicked.connect(
            lambda row, _col: self._jump_to_pool_job("source", row)
        )
        src_layout.addWidget(self.source_pool_table, 1)
        self.top_hsplitter.addWidget(self.source_box)

        # 1b. Right Box: Target Files
        self.target_box = DropGroupBox("Target Files (0)")
        self.target_box.setMinimumWidth(120)
        self.target_box.files_dropped.connect(lambda paths: self.add_target_files(paths))
        tgt_layout = QVBoxLayout(self.target_box)
        tgt_layout.setContentsMargins(5, 5, 5, 5)
        tgt_layout.setSpacing(4)

        tgt_bar = FlowBar(margin=0, h_spacing=3, v_spacing=3)
        self.btn_add_tgt_files = QPushButton("+ Files")
        self.btn_add_tgt_files.setToolTip("Add Target PDFs...")
        self.btn_add_tgt_files.clicked.connect(self._browse_add_target_files)
        tgt_bar.addWidget(self.btn_add_tgt_files)

        self.btn_add_tgt_folder = QPushButton("+ Folder")
        self.btn_add_tgt_folder.setToolTip("Add Target Folder...")
        self.btn_add_tgt_folder.clicked.connect(self._browse_add_target_folder)
        tgt_bar.addWidget(self.btn_add_tgt_folder)

        self.btn_tgt_up = QPushButton("▲")
        self.btn_tgt_up.setMaximumWidth(28)
        self.btn_tgt_up.setToolTip("Move selected Target row(s) up (Alt+Up)")
        self.btn_tgt_up.clicked.connect(lambda: self._move_selected_slots("target", -1))
        tgt_bar.addWidget(self.btn_tgt_up)

        self.btn_tgt_down = QPushButton("▼")
        self.btn_tgt_down.setMaximumWidth(28)
        self.btn_tgt_down.setToolTip("Move selected Target row(s) down (Alt+Down)")
        self.btn_tgt_down.clicked.connect(lambda: self._move_selected_slots("target", 1))
        tgt_bar.addWidget(self.btn_tgt_down)

        self.btn_remove_tgt = QPushButton("Remove")
        self.btn_remove_tgt.setToolTip("Remove selected Target file(s), leaving blank slot(s) (Delete)")
        self.btn_remove_tgt.clicked.connect(self._remove_selected_target_files)
        tgt_bar.addWidget(self.btn_remove_tgt)

        self.btn_clear_tgt = QPushButton("Clear")
        self.btn_clear_tgt.clicked.connect(self._clear_target_files)
        tgt_bar.addWidget(self.btn_clear_tgt)
        tgt_layout.addWidget(tgt_bar)

        self.target_pool_table = FilePoolTable(
            "target",
            "Drop Target PDFs or Folders here\n(Drag rows to reorder 1:1 pairing)",
        )
        self.target_pool_table.setMinimumWidth(100)
        self.target_pool_table.files_dropped.connect(
            lambda paths, slot: self.add_target_files(paths, drop_slot=slot)
        )
        self.target_pool_table.rows_reordered.connect(
            lambda slots, ins: self._reorder_slots("target", slots, ins)
        )
        self.target_pool_table.cross_box_dropped.connect(
            lambda other_slot, own_slot: self._on_cross_box_drop("source", other_slot, own_slot)
        )
        self.target_pool_table.delete_requested.connect(self._remove_selected_target_files)
        self.target_pool_table.move_up_requested.connect(
            lambda: self._move_selected_slots("target", -1)
        )
        self.target_pool_table.move_down_requested.connect(
            lambda: self._move_selected_slots("target", 1)
        )
        self.target_pool_table.customContextMenuRequested.connect(
            self._show_target_pool_context_menu
        )
        self.target_pool_table.itemSelectionChanged.connect(self._update_pairing_buttons)
        self.target_pool_table.cellDoubleClicked.connect(
            lambda row, _col: self._jump_to_pool_job("target", row)
        )
        tgt_layout.addWidget(self.target_pool_table, 1)
        self.top_hsplitter.addWidget(self.target_box)
        self.top_hsplitter.setSizes([285, 285])

        # Synchronize vertical scrolling between side-by-side Source and Target boxes
        self.source_pool_table.verticalScrollBar().valueChanged.connect(
            self._on_source_scroll_changed
        )
        self.target_pool_table.verticalScrollBar().valueChanged.connect(
            self._on_target_scroll_changed
        )

        self.left_vsplitter.addWidget(self.top_hsplitter)

        # 2. Bottom Box: Paired Transfer Queue
        self.queue_box = QGroupBox("Paired Transfer Queue (0)")
        self.queue_box.setMinimumWidth(200)
        q_layout = QVBoxLayout(self.queue_box)
        q_layout.setContentsMargins(6, 6, 6, 6)
        q_layout.setSpacing(4)

        # Row 1: Pairing controls (wrapping FlowBar)
        pair_bar = FlowBar(margin=0, h_spacing=4, v_spacing=3)
        self.btn_auto_pair = QPushButton("Auto-Pair")
        self.btn_auto_pair.setToolTip(
            "Reorder Source & Target rows to align best matches (Exact → Normalized → Fuzzy), "
            "keeping pinned manual pairs and separating unmatched files with blank slots."
        )
        self.btn_auto_pair.clicked.connect(self._run_auto_pair_button)
        pair_bar.addWidget(self.btn_auto_pair)

        self.btn_link_selected = QPushButton("Link Selected")
        self.btn_link_selected.setToolTip(
            "Align and pin 1 selected Source file with 1 selected Target file on the same row."
        )
        self.btn_link_selected.clicked.connect(self._link_selected_pool_files)
        pair_bar.addWidget(self.btn_link_selected)

        self.btn_unlink_selected = QPushButton("Unlink")
        self.btn_unlink_selected.setToolTip(
            "Separate selected pair(s) into unpaired slots while keeping both files in the boxes."
        )
        self.btn_unlink_selected.clicked.connect(self._unlink_selected_queue_jobs)
        pair_bar.addWidget(self.btn_unlink_selected)

        self.btn_swap_pools = QPushButton("Swap S↔T")
        self.btn_swap_pools.setToolTip(
            "Swap all PDFs between Source Files and Target Files (preserving row positions)."
        )
        self.btn_swap_pools.clicked.connect(self._swap_source_and_target_pools)
        pair_bar.addWidget(self.btn_swap_pools)

        self.btn_batch_menu = QPushButton("Batch")
        batch_menu = QMenu(self)
        self.act_add_pair = batch_menu.addAction("Add Blank Pair")
        self.act_add_pair.triggered.connect(self._add_blank_pair)
        self.act_add_folders = batch_menu.addAction("Add Folder Pairs...")
        self.act_add_folders.triggered.connect(self._add_folders_dialog)
        batch_menu.addSeparator()
        self.act_set_output_dir = batch_menu.addAction("Set Output Folder for All...")
        self.act_set_output_dir.triggered.connect(self._set_batch_output_folder)
        self.act_apply_mapping_all = batch_menu.addAction("Apply Active Mapping to All")
        self.act_apply_mapping_all.triggered.connect(self._apply_mapping_to_all)
        self.act_retry_failed = batch_menu.addAction("Retry Failed Jobs")
        self.act_retry_failed.triggered.connect(
            lambda: self._run_transfer(dry_run=False, retry_failed_only=True)
        )
        batch_menu.addSeparator()
        self.act_load_manifest = batch_menu.addAction("Load Manifest...")
        self.act_load_manifest.triggered.connect(self._load_manifest_dialog)
        self.act_save_manifest = batch_menu.addAction("Save Manifest...")
        self.act_save_manifest.triggered.connect(self._save_manifest_dialog)
        self.btn_batch_menu.setMenu(batch_menu)
        pair_bar.addWidget(self.btn_batch_menu)
        q_layout.addWidget(pair_bar)

        # Row 2: Queue selection, Run toggle & remove controls (wrapping FlowBar)
        q_bar = FlowBar(margin=0, h_spacing=4, v_spacing=3)
        self.btn_check_all = QPushButton("Check All")
        self.btn_check_all.clicked.connect(lambda: self._set_jobs_enabled(all_rows=True, enabled=True))
        q_bar.addWidget(self.btn_check_all)

        self.btn_uncheck_all = QPushButton("Uncheck All")
        self.btn_uncheck_all.clicked.connect(lambda: self._set_jobs_enabled(all_rows=True, enabled=False))
        q_bar.addWidget(self.btn_uncheck_all)

        self.btn_check_selected = QPushButton("Check Selected")
        self.btn_check_selected.setToolTip("Toggle Run checkbox for all selected queue rows.")
        self.btn_check_selected.clicked.connect(self._toggle_selected_jobs_enabled)
        q_bar.addWidget(self.btn_check_selected)

        self.btn_remove_job = QPushButton("Remove")
        self.btn_remove_job.setToolTip("Remove selected pair(s) from the queue and file boxes.")
        self.btn_remove_job.clicked.connect(self._remove_selected_jobs)
        q_bar.addWidget(self.btn_remove_job)

        self.btn_clear_jobs = QPushButton("Clear")
        self.btn_clear_jobs.clicked.connect(self._clear_all_jobs)
        q_bar.addWidget(self.btn_clear_jobs)
        q_layout.addWidget(q_bar)

        self.queue_table = QueueTableWidget()
        self.queue_table.setMinimumWidth(160)
        self.queue_table.itemChanged.connect(self._on_queue_item_changed)
        self.queue_table.currentCellChanged.connect(self._on_queue_current_cell_changed)
        self.queue_table.itemSelectionChanged.connect(self._update_run_actions)
        self.queue_table.delete_requested.connect(self._remove_selected_jobs)
        self.queue_table.customContextMenuRequested.connect(self._show_queue_context_menu)
        q_layout.addWidget(self.queue_table, 1)

        self.left_vsplitter.addWidget(self.queue_box)
        self.left_vsplitter.setSizes([420, 280])

        return pane

    def _on_source_scroll_changed(self, value: int) -> None:
        if self._syncing_scroll:
            return
        self._syncing_scroll = True
        try:
            self.target_pool_table.verticalScrollBar().setValue(value)
        finally:
            self._syncing_scroll = False

    def _on_target_scroll_changed(self, value: int) -> None:
        if self._syncing_scroll:
            return
        self._syncing_scroll = True
        try:
            self.source_pool_table.verticalScrollBar().setValue(value)
        finally:
            self._syncing_scroll = False

    def _build_right_workspace_pane(self) -> QWidget:
        pane = QWidget()
        pane.setMinimumWidth(280)
        layout = QVBoxLayout(pane)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        # Selected pair files bar
        pair_group = QGroupBox("Selected Pair")
        files_form = QFormLayout(pair_group)
        files_form.setContentsMargins(8, 6, 8, 6)
        files_form.setVerticalSpacing(4)

        src_row = QHBoxLayout()
        self.src_edit = FileDropLineEdit()
        self.src_edit.setMinimumWidth(60)
        self.src_edit.setPlaceholderText("Source PDF or Portable Bundle (.pdfclone.zip / .json / .xfdf)")
        self.src_edit.editingFinished.connect(self._on_source_edit_finished)
        self.src_edit.file_dropped.connect(self.load_source)
        self.src_edit.paths_dropped.connect(self.add_source_files)
        btn_src = QPushButton("Browse...")
        btn_src.setToolTip("Browse Source PDF or Portable Bundle...")
        btn_src.clicked.connect(self._browse_source)
        src_row.addWidget(self.src_edit, 1)
        src_row.addWidget(btn_src)
        files_form.addRow("Source:", src_row)

        tgt_row = QHBoxLayout()
        self.tgt_edit = FileDropLineEdit()
        self.tgt_edit.setMinimumWidth(60)
        self.tgt_edit.setPlaceholderText("Target PDF (book version to receive customizations)")
        self.tgt_edit.editingFinished.connect(self._on_target_edit_finished)
        self.tgt_edit.file_dropped.connect(self.load_target)
        self.tgt_edit.paths_dropped.connect(self.add_target_files)
        btn_tgt = QPushButton("Browse...")
        btn_tgt.setToolTip("Browse Target PDF...")
        btn_tgt.clicked.connect(self._browse_target)
        tgt_row.addWidget(self.tgt_edit, 1)
        tgt_row.addWidget(btn_tgt)
        files_form.addRow("Target:", tgt_row)

        out_row = QHBoxLayout()
        self.out_edit = QLineEdit()
        self.out_edit.setMinimumWidth(60)
        self.out_edit.setPlaceholderText("Output PDF (defaults to <target>_cloned.pdf)")
        self.out_edit.editingFinished.connect(self._on_output_edit_finished)
        self.btn_out = QPushButton("Browse...")
        self.btn_out.setToolTip("Browse Output PDF...")
        self.btn_out.clicked.connect(self._browse_output)
        out_row.addWidget(self.out_edit, 1)
        out_row.addWidget(self.btn_out)
        files_form.addRow("Output:", out_row)

        overwrite_bar = FlowBar(margin=0, h_spacing=10, v_spacing=2)
        self.chk_in_place = QCheckBox("Overwrite target PDF")
        self.chk_in_place.setToolTip(
            "Overwrite the target (destination) PDF directly instead of creating a new "
            "<target>_cloned.pdf file (applies to all queued jobs)."
        )
        self.chk_in_place.toggled.connect(self._on_in_place_toggled)
        overwrite_bar.addWidget(self.chk_in_place)

        self.chk_backup = QCheckBox("Create .bak backup")
        self.chk_backup.setChecked(True)
        self.chk_backup.setEnabled(False)
        self.chk_backup.setToolTip(
            "Save a copy of the original target PDF as <target>.pdf.bak before overwriting. "
            "Uncheck to overwrite directly without creating an extra file."
        )
        self.chk_backup.toggled.connect(self._on_backup_toggled)
        overwrite_bar.addWidget(self.chk_backup)
        files_form.addRow("", overwrite_bar)

        layout.addWidget(pair_group)

        # Compact Collapsible Transfer Settings bar (wraps Alignment below Categories when narrow)
        self.settings_section = CollapsibleSection("Transfer Settings", collapsed=False)
        settings_flow = FlowBar(margin=0, h_spacing=10, v_spacing=6)

        cat_group = QGroupBox("Categories && Merge Policy")
        cat_grid = QGridLayout(cat_group)
        cat_grid.setContentsMargins(6, 4, 6, 4)
        cat_grid.setVerticalSpacing(3)
        cat_grid.setColumnStretch(0, 1)
        cat_grid.setColumnStretch(1, 0)
        self.cat_checks: dict[TransferCategory, QCheckBox] = {}
        self.cat_policies: dict[TransferCategory, QComboBox] = {}

        for r_idx, cat in enumerate(TransferCategory):
            chk = QCheckBox(_CATEGORY_LABELS[cat])
            chk.setChecked(cat != TransferCategory.METADATA)
            chk.toggled.connect(self._on_transfer_setting_changed)
            combo = QComboBox()
            combo.addItems(["replace", "merge", "skip"])
            combo.setCurrentText(
                "replace"
                if cat in {TransferCategory.OUTLINE, TransferCategory.PAGE_LABELS}
                else "merge"
            )
            combo.currentTextChanged.connect(self._on_transfer_setting_changed)
            cat_grid.addWidget(chk, r_idx, 0)
            cat_grid.addWidget(combo, r_idx, 1)
            self.cat_checks[cat] = chk
            self.cat_policies[cat] = combo

        align_group = QGroupBox("Alignment && Unmapped Handling")
        align_form = QFormLayout(align_group)
        align_form.setContentsMargins(6, 4, 6, 4)
        align_form.setVerticalSpacing(6)

        self.align_combo = QComboBox()
        self.align_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.align_combo.setMinimumContentsLength(18)
        self.align_combo.addItem("Page-Box Proportional (Recommended)", AlignmentMode.PAGE_BOX.value)
        self.align_combo.addItem("Exact 1:1 Coordinates", AlignmentMode.EXACT.value)
        self.align_combo.addItem("Content-Aware Visual Alignment", AlignmentMode.CONTENT_AWARE.value)
        self.align_combo.currentIndexChanged.connect(self._on_alignment_changed)
        align_form.addRow("Coordinate Mode:", self.align_combo)

        self.unmapped_combo = QComboBox()
        self.unmapped_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.unmapped_combo.setMinimumContentsLength(18)
        self.unmapped_combo.addItem("Preserve Unlinked Headings", UnmappedPolicy.PRESERVE_UNLINKED.value)
        self.unmapped_combo.addItem("Snap to Nearest Mapped Page", UnmappedPolicy.SNAP_NEAREST.value)
        self.unmapped_combo.addItem("Drop Unmapped Items", UnmappedPolicy.DROP.value)
        self.unmapped_combo.currentIndexChanged.connect(self._on_transfer_setting_changed)
        align_form.addRow("Unmapped Pages:", self.unmapped_combo)

        settings_flow.addWidget(cat_group)
        settings_flow.addWidget(align_group)

        self.settings_section.set_content_widget(settings_flow)
        layout.addWidget(self.settings_section)

        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        # 4-Tab Workspace
        self.tabs = QTabWidget()
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.tabs.setMinimumWidth(240)
        layout.addWidget(self.tabs, 1)

        self._build_mapping_tab()
        self._build_preview_tab()
        self._build_outline_labels_tab()
        self._build_report_tab()

        return pane

    def _build_mapping_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        controls = FlowBar(margin=0, h_spacing=4, v_spacing=4)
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
        self.ranges_edit.setMinimumWidth(140)
        self.ranges_edit.setPlaceholderText("e.g. 1-12->1-12, 13-400->15-402")
        controls.addWidget(self.ranges_edit)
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

        layout.addWidget(controls)

        self.map_table = QTableWidget(0, 6)
        self.map_table.setHorizontalHeaderLabels(
            ["Source Page", "Source Label", "Target Page (1-based, blank=unmapped)", "Target Label", "Confidence", "Method"]
        )
        configure_interactive_header(self.map_table, [88, 110, 220, 110, 88, 100])
        self.map_table.cellChanged.connect(self._on_map_cell_changed)
        self.map_table.cellDoubleClicked.connect(self._on_map_row_double_clicked)
        layout.addWidget(self.map_table, 1)

        self.tabs.addTab(tab, "1. Page Mapping")

    def _build_preview_tab(self) -> None:
        self.preview_widget = SideBySidePreviewWidget()
        self.preview_widget.compute_align_requested.connect(self._run_align_page)
        self.preview_widget.nudge_changed.connect(self._on_nudge_changed)
        self.tabs.addTab(self.preview_widget, "2. Visual Preview && Alignment")

    def _build_outline_labels_tab(self) -> None:
        tab = QWidget()
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(6, 6, 6, 6)
        split = QSplitter(Qt.Orientation.Horizontal)
        outer.addWidget(split, 1)

        left_w = QWidget()
        left = QVBoxLayout(left_w)
        left.setContentsMargins(0, 0, 0, 0)
        lbl_out = QLabel("Outline (Bookmarks) Preview — Red = Unmapped Page")
        lbl_out.setMinimumWidth(0)
        lbl_out.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        left.addWidget(lbl_out)
        self.outline_tree = QTreeWidget()
        self.outline_tree.setHeaderLabels(["Title", "Source Page", "Remapped Target"])
        configure_interactive_header(self.outline_tree, [240, 90, 115])
        left.addWidget(self.outline_tree, 1)
        split.addWidget(left_w)

        right_w = QWidget()
        right = QVBoxLayout(right_w)
        right.setContentsMargins(0, 0, 0, 0)
        lbl_pg = QLabel("Page Labels Preview (First 200 Target Pages)")
        lbl_pg.setMinimumWidth(0)
        lbl_pg.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        right.addWidget(lbl_pg)
        self.labels_table = QTableWidget(0, 2)
        self.labels_table.setHorizontalHeaderLabels(["Target Page #", "Resulting Label"])
        configure_interactive_header(self.labels_table, [110, 160])
        right.addWidget(self.labels_table, 1)
        split.addWidget(right_w)

        self.tabs.addTab(tab, "3. Outline && Page Labels")

    def _build_report_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        self.report_table = QTableWidget(0, 7)
        self.report_table.setHorizontalHeaderLabels(
            ["Category", "Added", "Replaced", "Merged", "Dup Skipped", "Unmapped Skipped", "Snapped"]
        )
        configure_interactive_header(self.report_table, [120, 75, 80, 75, 95, 125, 80])
        layout.addWidget(self.report_table, 1)

        layout.addWidget(QLabel("Transfer Log & Warnings:"))
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        layout.addWidget(self.log_text, 1)

        self.tabs.addTab(tab, "4. Dry Run && Log")

    def _on_transfer_setting_changed(self) -> None:
        self._update_settings_summary()
        self._refresh_outline_and_labels_preview()
        self._mark_completed_jobs_pending()

    def _mark_completed_jobs_pending(self, *, refresh: bool = True) -> None:
        if self._active_batch_worker is not None:
            return
        changed = False
        for job in self.jobs:
            if job.status in (BatchJobStatus.DONE, BatchJobStatus.DRY_RUN_OK):
                job.status = BatchJobStatus.PENDING
                changed = True
        if changed and refresh:
            self._refresh_queue_table()

    def _update_settings_summary(self) -> None:
        enabled_parts = [
            f"{_CATEGORY_SHORT_LABELS[c]} ({self.cat_policies[c].currentText()})"
            for c in TransferCategory
            if self.cat_checks[c].isChecked()
        ]
        cats_txt = ", ".join(enabled_parts) if enabled_parts else "No categories enabled"
        align_txt = self.align_combo.currentText().split(" (")[0]
        summary = f"{cats_txt}  |  {align_txt}"
        if self.chk_in_place.isChecked():
            summary += (
                "  |  Overwrite target (.bak)"
                if self.chk_backup.isChecked()
                else "  |  Overwrite target (no backup)"
            )
        self.settings_section.set_summary(summary)

    # ------------------------------------------------------------------
    # Settings Persistence
    # ------------------------------------------------------------------

    def _header_width_targets(self) -> dict[str, QTableWidget | QTreeWidget]:
        return {
            "source_pool": self.source_pool_table,
            "target_pool": self.target_pool_table,
            "queue": self.queue_table,
            "map": self.map_table,
            "outline": self.outline_tree,
            "labels": self.labels_table,
            "report": self.report_table,
        }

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
        self.chk_backup.setChecked(self.settings.create_backup)
        self.chk_in_place.setChecked(self.settings.in_place)
        self._sync_output_controls()
        self.chk_recursive_drop.setChecked(self.settings.include_subfolders_on_drop)
        self.settings_section.set_collapsed(self.settings.settings_collapsed)

        if self.settings.window_geometry_b64:
            try:
                raw = base64.b64decode(self.settings.window_geometry_b64.encode("ascii"))
                self.restoreGeometry(QByteArray(raw))
            except Exception:  # noqa: BLE001
                pass
        if len(self.settings.left_right_splitter_sizes) == 2:
            self.main_hsplitter.setSizes(self.settings.left_right_splitter_sizes)
        if len(self.settings.left_vsplitter_sizes) == 2:
            self.left_vsplitter.setSizes(self.settings.left_vsplitter_sizes)
        if len(self.settings.top_hsplitter_sizes) == 2:
            self.top_hsplitter.setSizes(self.settings.top_hsplitter_sizes)

        for key, widget in self._header_width_targets().items():
            saved = self.settings.table_column_widths.get(key)
            if saved:
                apply_header_widths(widget, saved)

    def _save_settings(self) -> None:
        self.settings.categories = {c.value: chk.isChecked() for c, chk in self.cat_checks.items()}
        self.settings.merge_policies = {
            c.value: cmb.currentText() for c, cmb in self.cat_policies.items()
        }
        self.settings.alignment_mode = str(self.align_combo.currentData())
        self.settings.unmapped_policy = str(self.unmapped_combo.currentData())
        self.settings.in_place = self.chk_in_place.isChecked()
        self.settings.create_backup = self.chk_backup.isChecked()
        self.settings.include_subfolders_on_drop = self.chk_recursive_drop.isChecked()
        self.settings.settings_collapsed = self.settings_section.is_collapsed()
        self.settings.window_geometry_b64 = base64.b64encode(
            bytes(self.saveGeometry())
        ).decode("ascii")
        self.settings.left_right_splitter_sizes = self.main_hsplitter.sizes()
        self.settings.left_vsplitter_sizes = self.left_vsplitter.sizes()
        self.settings.top_hsplitter_sizes = self.top_hsplitter.sizes()
        self.settings.table_column_widths = {
            key: get_header_widths(widget)
            for key, widget in self._header_width_targets().items()
        }
        self.settings.save()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._save_settings()
        self.preview_widget.close_docs()
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # Side-by-Side 1-to-1 File Slots & Auto/Manual Pairing
    # ------------------------------------------------------------------

    def _normalize_slots(self) -> None:
        """Pad Source and Target slot lists to equal length and trim trailing double-blanks."""
        n = max(len(self.source_slots), len(self.target_slots))
        if len(self.source_slots) < n:
            self.source_slots.extend([None] * (n - len(self.source_slots)))
        if len(self.target_slots) < n:
            self.target_slots.extend([None] * (n - len(self.target_slots)))
        while self.source_slots and self.source_slots[-1] is None and self.target_slots[-1] is None:
            self.source_slots.pop()
            self.target_slots.pop()

    def _slots_for_role(self, role: str) -> list[Path | None]:
        return self.source_slots if role == "source" else self.target_slots

    def _sync_jobs_from_slots(self, *, preserve_draft_job: BatchJob | None = None) -> None:
        """Rebuild paired queue jobs 1-to-1 from aligned ``(source_slots[i], target_slots[i])`` rows."""
        self._normalize_slots()
        cur_job = self._current_job()

        # Index existing jobs by (src_key, tgt_key) queue so duplicate pairs still reuse cleanly
        existing_by_pair: dict[tuple[str, str], list[BatchJob]] = {}
        for job in self.jobs:
            if job.source_path is not None and job.target_path is not None:
                pk = (norm_path_key(job.source_path), norm_path_key(job.target_path))
                existing_by_pair.setdefault(pk, []).append(job)

        new_jobs: list[BatchJob] = []
        for s_path, t_path in zip(self.source_slots, self.target_slots):
            if s_path is None or t_path is None:
                continue
            pk = (norm_path_key(s_path), norm_path_key(t_path))
            reused_list = existing_by_pair.get(pk)
            if reused_list:
                job = reused_list.pop(0)
                job.source_path = s_path
                job.target_path = t_path
                if pk in self._pinned_pairs:
                    job.pair_pinned = True
                    job.pair_match_kind = PairMatchKind.MANUAL
                    job.pair_confidence = 1.0
                elif not job.pair_pinned:
                    kind, conf = classify_file_pair(s_path, t_path)
                    job.pair_match_kind = kind
                    job.pair_confidence = conf
                new_jobs.append(job)
            else:
                if pk in self._pinned_pairs:
                    kind, conf, pinned = PairMatchKind.MANUAL, 1.0, True
                else:
                    kind, conf = classify_file_pair(s_path, t_path)
                    pinned = False
                new_jobs.append(
                    BatchJob(
                        source_path=s_path,
                        target_path=t_path,
                        pair_match_kind=kind,
                        pair_confidence=conf,
                        pair_pinned=pinned,
                    )
                )

        if preserve_draft_job is not None and preserve_draft_job not in new_jobs:
            new_jobs.append(preserve_draft_job)

        self.jobs = new_jobs
        self._sync_selection_after_jobs_change(cur_job)

    def _add_files_to_slots(
        self,
        role: str,
        paths: list[Path],
        *,
        drop_slot: int = -1,
    ) -> int:
        own_slots = self._slots_for_role(role)
        existing_files = [p for p in own_slots if p is not None]
        added, dups, unsup = collect_dropped_files(
            paths,
            role=role,  # type: ignore[arg-type]
            recursive=self.chk_recursive_drop.isChecked(),
            existing=existing_files,
        )
        if added:
            self._normalize_slots()
            if (
                len(added) == 1
                and 0 <= drop_slot < len(own_slots)
                and own_slots[drop_slot] is None
            ):
                own_slots[drop_slot] = added[0]
            else:
                last_used = -1
                for idx in range(len(own_slots) - 1, -1, -1):
                    if own_slots[idx] is not None:
                        last_used = idx
                        break
                insert_pos = last_used + 1
                for offset, file_path in enumerate(added):
                    pos = insert_pos + offset
                    if pos < len(own_slots):
                        own_slots[pos] = file_path
                    else:
                        own_slots.append(file_path)

            if role == "source":
                self.settings.last_source_dir = str(added[-1].parent)
            else:
                self.settings.last_target_dir = str(added[-1].parent)
            self._sync_jobs_from_slots()

        self._report_add_summary(role, len(added), dups, unsup)
        return len(added)

    def add_source_files(self, paths: list[Path], *, drop_slot: int = -1) -> int:
        """Add dropped or browsed files/folders to Source Files without auto-reordering."""
        return self._add_files_to_slots("source", paths, drop_slot=drop_slot)

    def add_target_files(self, paths: list[Path], *, drop_slot: int = -1) -> int:
        """Add dropped or browsed files/folders to Target Files without auto-reordering."""
        return self._add_files_to_slots("target", paths, drop_slot=drop_slot)

    def _report_add_summary(self, role: str, added: int, dups: int, unsup: int) -> None:
        parts: list[str] = []
        if added:
            parts.append(f"Added {added} {role} file(s)")
        else:
            parts.append(f"No new {role} files added")
        skipped: list[str] = []
        if dups:
            skipped.append(f"{dups} duplicate(s)")
        if unsup:
            skipped.append(f"{unsup} unsupported")
        if skipped:
            parts.append(f"skipped {', '.join(skipped)}")
        parts.append(f"{len(self.jobs)} pair(s) aligned")
        self.statusBar().showMessage(" — ".join(parts))

    def _browse_add_source_files(self) -> None:
        start_dir = self.settings.last_source_dir or ""
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Add Source PDFs or Portable Bundles",
            start_dir,
            "PDF & Bundles (*.pdf *.pdfclone.zip *.pdfclone.json *.xfdf);;All Files (*.*)",
        )
        if files:
            self.add_source_files([Path(f) for f in files])

    def _browse_add_source_folder(self) -> None:
        start_dir = self.settings.last_source_dir or ""
        folder = QFileDialog.getExistingDirectory(self, "Add Source Folder", start_dir)
        if folder:
            self.add_source_files([Path(folder)])

    def _browse_add_target_files(self) -> None:
        start_dir = self.settings.last_target_dir or ""
        files, _ = QFileDialog.getOpenFileNames(
            self, "Add Target PDFs", start_dir, "PDF Files (*.pdf);;All Files (*.*)"
        )
        if files:
            self.add_target_files([Path(f) for f in files])

    def _browse_add_target_folder(self) -> None:
        start_dir = self.settings.last_target_dir or ""
        folder = QFileDialog.getExistingDirectory(self, "Add Target Folder", start_dir)
        if folder:
            self.add_target_files([Path(folder)])

    def _remove_selected_slots_as_blanks(self, role: str) -> None:
        """Replace selected Source or Target slots with blank slots so other pairs stay aligned."""
        table = self.source_pool_table if role == "source" else self.target_pool_table
        slots = self._slots_for_role(role)
        selected_indices = table.selected_slot_indices()
        if not selected_indices:
            return
        removed_count = 0
        for idx in selected_indices:
            if 0 <= idx < len(slots) and slots[idx] is not None:
                slots[idx] = None
                removed_count += 1
        self._sync_jobs_from_slots()
        if removed_count:
            self.statusBar().showMessage(
                f"Removed {removed_count} {role} file(s) (replaced with blank slot(s))."
            )

    def _remove_selected_source_files(self) -> None:
        self._remove_selected_slots_as_blanks("source")

    def _remove_selected_target_files(self) -> None:
        self._remove_selected_slots_as_blanks("target")

    def _clear_source_files(self) -> None:
        if not self.source_files:
            return
        self.source_slots = [None] * len(self.source_slots)
        self._sync_jobs_from_slots()
        self.statusBar().showMessage("Cleared Source Files.")

    def _clear_target_files(self) -> None:
        if not self.target_files:
            return
        self.target_slots = [None] * len(self.target_slots)
        self._sync_jobs_from_slots()
        self.statusBar().showMessage("Cleared Target Files.")

    def _select_pool_slots(self, role: str, slot_indices: list[int]) -> None:
        table = self.source_pool_table if role == "source" else self.target_pool_table
        wanted = set(slot_indices)
        table.blockSignals(True)
        table.clearSelection()
        for r in range(table.rowCount()):
            if table.slot_index_for_row(r) in wanted:
                table.selectionModel().select(
                    table.model().index(r, 0),
                    QItemSelectionModel.SelectionFlag.Select
                    | QItemSelectionModel.SelectionFlag.Rows,
                )
        table.blockSignals(False)
        self._update_pairing_buttons()

    def _reorder_slots(self, role: str, slot_indices: list[int], insert_before: int) -> None:
        """Reorder slots within a single box (Source or Target), updating 1-to-1 pairings."""
        self._normalize_slots()
        own_slots = self._slots_for_role(role)
        valid = sorted({i for i in slot_indices if 0 <= i < len(own_slots)})
        if not valid:
            return

        moving = [own_slots[i] for i in valid]
        count_before = sum(1 for i in valid if i < insert_before)
        remaining = [val for idx, val in enumerate(own_slots) if idx not in set(valid)]
        target_pos = max(0, min(len(remaining), insert_before - count_before))
        new_slots = remaining[:target_pos] + moving + remaining[target_pos:]

        if role == "source":
            self.source_slots = new_slots
        else:
            self.target_slots = new_slots

        self._sync_jobs_from_slots()
        new_selected = list(range(target_pos, target_pos + len(moving)))
        self._select_pool_slots(role, new_selected)
        self.statusBar().showMessage(
            f"Reordered {len(moving)} {role} row(s) — {len(self.jobs)} pair(s) aligned."
        )

    def _move_selected_slots(self, role: str, delta: int) -> None:
        """Nudge selected rows up (delta=-1) or down (delta=+1) within one box."""
        if delta == 0:
            return
        self._normalize_slots()
        table = self.source_pool_table if role == "source" else self.target_pool_table
        own_slots = self._slots_for_role(role)
        selected = sorted({i for i in table.selected_slot_indices() if 0 <= i < len(own_slots)})
        if not selected:
            return

        if delta < 0:
            if selected[0] == 0:
                return
            for i in selected:
                own_slots[i - 1], own_slots[i] = own_slots[i], own_slots[i - 1]
            new_sel = [i - 1 for i in selected]
        else:
            if selected[-1] >= len(own_slots) - 1:
                own_slots.append(None)
            for i in reversed(selected):
                own_slots[i + 1], own_slots[i] = own_slots[i], own_slots[i + 1]
            new_sel = [i + 1 for i in selected]

        self._sync_jobs_from_slots()
        self._select_pool_slots(role, new_sel)

    def _insert_blank_slot(self, role: str, at_slot: int) -> None:
        self._normalize_slots()
        own_slots = self._slots_for_role(role)
        pos = max(0, min(len(own_slots), at_slot))
        own_slots.insert(pos, None)
        self._sync_jobs_from_slots()
        self.statusBar().showMessage(f"Inserted blank slot in {role} at row {pos + 1}.")

    def _delete_slots_shift_up(self, role: str, slot_indices: list[int]) -> None:
        self._normalize_slots()
        own_slots = self._slots_for_role(role)
        to_remove = sorted({i for i in slot_indices if 0 <= i < len(own_slots)}, reverse=True)
        if not to_remove:
            return
        for idx in to_remove:
            own_slots.pop(idx)
        self._sync_jobs_from_slots()
        self.statusBar().showMessage(
            f"Deleted {len(to_remove)} {role} slot(s) and shifted rows up."
        )

    def _compact_blank_slots(self, role: str) -> None:
        own_slots = self._slots_for_role(role)
        compacted: list[Path | None] = [p for p in own_slots if p is not None]
        if role == "source":
            self.source_slots = compacted
        else:
            self.target_slots = compacted
        self._sync_jobs_from_slots()
        self.statusBar().showMessage(f"Compacted blank gaps in {role} files.")

    def _on_cross_box_drop(self, dragged_role: str, dragged_slot: int, target_slot: int) -> None:
        """Align a file dragged from one box onto a specific row of the opposite box."""
        self._normalize_slots()
        own_slots = self._slots_for_role(dragged_role)
        other_slots = self._slots_for_role("target" if dragged_role == "source" else "source")
        if not (0 <= dragged_slot < len(own_slots)) or own_slots[dragged_slot] is None:
            return
        if target_slot < 0:
            return
        while len(own_slots) <= target_slot:
            own_slots.append(None)
        while len(other_slots) <= target_slot:
            other_slots.append(None)

        if dragged_slot != target_slot:
            own_slots[dragged_slot], own_slots[target_slot] = (
                own_slots[target_slot],
                own_slots[dragged_slot],
            )

        s_path = self.source_slots[target_slot]
        t_path = self.target_slots[target_slot]
        if s_path is not None and t_path is not None:
            self._pinned_pairs.add((norm_path_key(s_path), norm_path_key(t_path)))
        self._sync_jobs_from_slots()
        self._select_pool_slots(dragged_role, [target_slot])
        if s_path is not None and t_path is not None:
            self.statusBar().showMessage(
                f"Aligned & pinned row {target_slot + 1}: {s_path.name} ↔ {t_path.name}"
            )

    def _run_auto_pair_button(self) -> None:
        count = self._run_auto_pair()
        self.statusBar().showMessage(
            f"Auto-Pair complete: {count} pair(s) aligned (unmatched files placed in separate rows)."
        )

    def _run_auto_pair(self) -> int:
        cur_job = self._current_job()
        complete_jobs = [
            j for j in self.jobs if j.source_path is not None and j.target_path is not None
        ]
        for j in complete_jobs:
            if j.source_path is not None and j.target_path is not None:
                pk = (norm_path_key(j.source_path), norm_path_key(j.target_path))
                if pk in self._pinned_pairs:
                    j.pair_pinned = True

        new_src, new_tgt, paired_jobs = build_auto_paired_slots(
            self.source_slots,
            self.target_slots,
            existing_jobs=complete_jobs,
        )
        self.source_slots = new_src
        self.target_slots = new_tgt
        self.jobs = paired_jobs
        self._sync_selection_after_jobs_change(cur_job)
        return len(paired_jobs)

    def _link_selected_pool_files(self) -> None:
        sel_src = self.source_pool_table.selected_paths()
        sel_tgt = self.target_pool_table.selected_paths()
        if len(sel_src) != 1 or len(sel_tgt) != 1:
            QMessageBox.information(
                self,
                "Link Selected",
                "Select exactly 1 Source file and 1 Target file to align and pin them on the same row.",
            )
            return
        self.link_files(sel_src[0], sel_tgt[0])

    def link_files(self, source_path: Path, target_path: Path) -> BatchJob:
        """Align ``source_path`` and ``target_path`` onto the same row and pin the pair."""
        self._normalize_slots()
        sk = norm_path_key(source_path)
        tk = norm_path_key(target_path)

        src_idx = next(
            (i for i, p in enumerate(self.source_slots) if p is not None and norm_path_key(p) == sk),
            -1,
        )
        tgt_idx = next(
            (i for i, p in enumerate(self.target_slots) if p is not None and norm_path_key(p) == tk),
            -1,
        )

        if src_idx < 0 and tgt_idx < 0:
            self.source_slots.append(source_path)
            self.target_slots.append(target_path)
            row_idx = len(self.source_slots) - 1
        elif src_idx >= 0 and tgt_idx < 0:
            if self.target_slots[src_idx] is None:
                self.target_slots[src_idx] = target_path
                row_idx = src_idx
            else:
                # Move displaced target to a separate unpaired slot so it isn't lost
                displaced = self.target_slots[src_idx]
                self.target_slots[src_idx] = target_path
                self.source_slots.append(None)
                self.target_slots.append(displaced)
                row_idx = src_idx
        elif src_idx < 0 and tgt_idx >= 0:
            if self.source_slots[tgt_idx] is None:
                self.source_slots[tgt_idx] = source_path
                row_idx = tgt_idx
            else:
                displaced = self.source_slots[tgt_idx]
                self.source_slots[tgt_idx] = source_path
                self.source_slots.append(displaced)
                self.target_slots.append(None)
                row_idx = tgt_idx
        else:
            # Both exist: swap target_slots[tgt_idx] into src_idx so both sit at row src_idx
            if src_idx != tgt_idx:
                self.target_slots[src_idx], self.target_slots[tgt_idx] = (
                    self.target_slots[tgt_idx],
                    self.target_slots[src_idx],
                )
            row_idx = src_idx

        self._pinned_pairs.add((sk, tk))
        self._sync_jobs_from_slots()

        # Select the newly pinned job in queue
        found_job: BatchJob | None = None
        for idx, job in enumerate(self.jobs):
            if (
                job.source_path is not None
                and job.target_path is not None
                and norm_path_key(job.source_path) == sk
                and norm_path_key(job.target_path) == tk
            ):
                found_job = job
                self._select_job(idx)
                break
        self._select_pool_slots("source", [row_idx])
        self._select_pool_slots("target", [row_idx])
        self.statusBar().showMessage(
            f"Linked & pinned row {row_idx + 1}: {source_path.name} ↔ {target_path.name}"
        )
        assert found_job is not None
        return found_job

    def _unlink_slot_indices(self, slot_indices: list[int]) -> int:
        """Separate paired slot(s) ``(S, T)`` into ``(S, None)`` and ``(None, T)`` keeping both files."""
        self._normalize_slots()
        unlinked = 0
        appended_targets: list[Path] = []
        for idx in sorted({i for i in slot_indices if 0 <= i < len(self.source_slots)}):
            s_path = self.source_slots[idx]
            t_path = self.target_slots[idx]
            if s_path is not None and t_path is not None:
                self._pinned_pairs.discard((norm_path_key(s_path), norm_path_key(t_path)))
                self.target_slots[idx] = None
                appended_targets.append(t_path)
                unlinked += 1
        for t_path in appended_targets:
            self.source_slots.append(None)
            self.target_slots.append(t_path)
        if unlinked:
            self._sync_jobs_from_slots()
        return unlinked

    def _unlink_selected_queue_jobs(self) -> None:
        rows = self.queue_table.selected_row_indices()
        if not rows and 0 <= self._current_job_index < len(self.jobs):
            rows = [self._current_job_index]
        if not rows:
            return
        slot_indices: list[int] = []
        for r in rows:
            if 0 <= r < len(self.jobs):
                slot_idx = self._find_slot_for_job(self.jobs[r])
                if slot_idx >= 0:
                    slot_indices.append(slot_idx)
        count = self._unlink_slot_indices(slot_indices)
        if count:
            self.statusBar().showMessage(
                f"Unlinked {count} pair(s) (files kept in separate unpaired slots)."
            )

    def _find_slot_for_job(self, job: BatchJob) -> int:
        if job.source_path is None or job.target_path is None:
            return -1
        sk = norm_path_key(job.source_path)
        tk = norm_path_key(job.target_path)
        for idx, (s, t) in enumerate(zip(self.source_slots, self.target_slots)):
            if s is not None and t is not None and norm_path_key(s) == sk and norm_path_key(t) == tk:
                return idx
        return -1

    def _swap_source_and_target_pools(self) -> None:
        if not self.source_slots and not self.target_slots:
            return
        self._normalize_slots()
        new_sources: list[Path | None] = []
        new_targets: list[Path | None] = []
        kept_bundles = 0
        for s_path, t_path in zip(self.source_slots, self.target_slots):
            if s_path is not None and not is_supported_target_file(s_path):
                # Portable bundles can only stay in Source
                kept_bundles += 1
                new_sources.append(s_path)
                new_targets.append(None)
                if t_path is not None:
                    new_sources.append(t_path)
                    new_targets.append(None)
            else:
                new_sources.append(t_path)
                new_targets.append(s_path)

        self.source_slots = new_sources
        self.target_slots = new_targets
        self._pinned_pairs.clear()
        self._sync_jobs_from_slots()
        note = f" ({kept_bundles} bundle(s) kept in Source)" if kept_bundles else ""
        self.statusBar().showMessage(
            f"Swapped Source ↔ Target boxes{note} — {len(self.jobs)} pair(s) aligned."
        )

    def _sync_selection_after_jobs_change(self, previous_job: BatchJob | None) -> None:
        if previous_job is not None and previous_job in self.jobs:
            new_idx = self.jobs.index(previous_job)
            self._current_job_index = new_idx
            self._refresh_all_file_views()
            return
        self._current_job_index = -1
        self._refresh_all_file_views()
        if self.jobs:
            self._select_job(0)
        else:
            self._select_job(-1, inspect_files=False)

    def _refresh_all_file_views(self) -> None:
        self._refresh_pool_tables()
        self._refresh_queue_table()
        self._update_pairing_buttons()

    def _job_for_slot(self, slot_idx: int) -> BatchJob | None:
        if not (0 <= slot_idx < len(self.source_slots)):
            return None
        s = self.source_slots[slot_idx]
        t = self.target_slots[slot_idx]
        if s is None or t is None:
            return None
        sk, tk = norm_path_key(s), norm_path_key(t)
        for job in self.jobs:
            if (
                job.source_path is not None
                and job.target_path is not None
                and norm_path_key(job.source_path) == sk
                and norm_path_key(job.target_path) == tk
            ):
                return job
        return None

    def _refresh_pool_tables(self) -> None:
        self._normalize_slots()
        query = self.filter_edit.text().strip().lower()
        unpaired_only = self.chk_unpaired_only.isChecked()
        filtering_active = bool(query or unpaired_only)

        self.source_pool_table.set_reorder_enabled(not filtering_active)
        self.target_pool_table.set_reorder_enabled(not filtering_active)

        # Keep identical row indices between Source and Target boxes even when filtering!
        visible_slots: list[int] = []
        for idx, (s_path, t_path) in enumerate(zip(self.source_slots, self.target_slots)):
            is_paired = s_path is not None and t_path is not None
            if unpaired_only and is_paired:
                continue
            if query:
                hay = f"{s_path or ''} {t_path or ''}".lower()
                if query not in hay:
                    continue
            visible_slots.append(idx)

        self._populate_slot_table(
            self.source_pool_table,
            "source",
            visible_slots,
        )
        self._populate_slot_table(
            self.target_pool_table,
            "target",
            visible_slots,
        )

        src_count = len(self.source_files)
        tgt_count = len(self.target_files)
        src_unpaired = sum(
            1 for s, t in zip(self.source_slots, self.target_slots) if s is not None and t is None
        )
        tgt_unpaired = sum(
            1 for s, t in zip(self.source_slots, self.target_slots) if t is not None and s is None
        )
        self.source_box.setTitle(
            f"Source Files ({src_count}"
            + (f", {src_unpaired} unpaired)" if src_unpaired else ")")
        )
        self.target_box.setTitle(
            f"Target Files ({tgt_count}"
            + (f", {tgt_unpaired} unpaired)" if tgt_unpaired else ")")
        )

    def _populate_slot_table(
        self,
        table: FilePoolTable,
        role: str,
        visible_slots: list[int],
    ) -> None:
        prev_selected_slots = set(table.selected_slot_indices())
        own_slots = self.source_slots if role == "source" else self.target_slots
        other_slots = self.target_slots if role == "source" else self.source_slots

        italic_font = QFont(table.font())
        italic_font.setItalic(True)

        table.blockSignals(True)
        table.setRowCount(len(visible_slots))
        v_labels: list[str] = []

        for table_row, slot_idx in enumerate(visible_slots):
            v_labels.append(str(slot_idx + 1))
            own_path = own_slots[slot_idx]
            other_path = other_slots[slot_idx]

            if own_path is None:
                name_item = QTableWidgetItem("(blank slot)")
                name_item.setFont(italic_font)
                name_item.setForeground(QColor(150, 150, 150))
                name_item.setData(Qt.ItemDataRole.UserRole, "")
                name_item.setData(SLOT_INDEX_ROLE, slot_idx)
                name_item.setToolTip(
                    f"Blank {role} slot (row {slot_idx + 1}). Drop a file here or drag a row into this slot."
                )

                match_item = QTableWidgetItem("—")
                match_item.setForeground(QColor(160, 160, 160))
                match_item.setToolTip("Empty slot")
            else:
                name_item = QTableWidgetItem(own_path.name)
                name_item.setData(Qt.ItemDataRole.UserRole, str(own_path))
                name_item.setData(SLOT_INDEX_ROLE, slot_idx)
                name_item.setToolTip(str(own_path))

                if other_path is not None:
                    job = self._job_for_slot(slot_idx)
                    if job is not None:
                        status_text = job.pair_match_summary()
                        color = _MATCH_KIND_COLORS.get(job.pair_match_kind)
                    else:
                        kind, conf = classify_file_pair(
                            own_path if role == "source" else other_path,
                            other_path if role == "source" else own_path,
                        )
                        status_text = (
                            f"Fuzzy ({int(round(conf * 100))}%)"
                            if kind == PairMatchKind.FUZZY
                            else kind.value.title()
                        )
                        color = _MATCH_KIND_COLORS.get(kind)
                    status_tip = f"Row {slot_idx + 1} paired with:\n{other_path}"
                else:
                    status_text = "Unpaired"
                    color = _MATCH_KIND_COLORS[PairMatchKind.UNPAIRED]
                    status_tip = (
                        f"Row {slot_idx + 1} has no file on the opposite side. "
                        "Drag a row here, drop a file into the opposite blank slot, or click Auto-Pair."
                    )

                match_item = QTableWidgetItem(status_text)
                if color is not None:
                    match_item.setForeground(color)
                match_item.setToolTip(status_tip)

            table.setItem(table_row, 0, name_item)
            table.setItem(table_row, 1, match_item)

            if slot_idx in prev_selected_slots:
                table.selectionModel().select(
                    table.model().index(table_row, 0),
                    QItemSelectionModel.SelectionFlag.Select
                    | QItemSelectionModel.SelectionFlag.Rows,
                )

        table.setVerticalHeaderLabels(v_labels)
        table.blockSignals(False)

    def _jump_to_pool_job(self, role: str, row: int) -> None:
        table = self.source_pool_table if role == "source" else self.target_pool_table
        slot_idx = table.slot_index_for_row(row)
        job = self._job_for_slot(slot_idx)
        if job is not None and job in self.jobs:
            self._select_job(self.jobs.index(job))

    def _apply_filters(self) -> None:
        self._refresh_pool_tables()
        self._apply_queue_row_filter_only()
        self._update_pairing_buttons()

    def _update_pairing_buttons(self) -> None:
        busy = self._active_batch_worker is not None
        filtering = bool(self.filter_edit.text().strip() or self.chk_unpaired_only.isChecked())
        sel_src_paths = self.source_pool_table.selected_paths()
        sel_tgt_paths = self.target_pool_table.selected_paths()
        sel_src_slots = self.source_pool_table.selected_slot_indices()
        sel_tgt_slots = self.target_pool_table.selected_slot_indices()
        sel_queue = self.queue_table.selected_row_indices()

        self.btn_remove_src.setEnabled(not busy and bool(sel_src_paths))
        self.btn_clear_src.setEnabled(not busy and bool(self.source_files))
        self.btn_src_up.setEnabled(not busy and not filtering and bool(sel_src_slots))
        self.btn_src_down.setEnabled(not busy and not filtering and bool(sel_src_slots))

        self.btn_remove_tgt.setEnabled(not busy and bool(sel_tgt_paths))
        self.btn_clear_tgt.setEnabled(not busy and bool(self.target_files))
        self.btn_tgt_up.setEnabled(not busy and not filtering and bool(sel_tgt_slots))
        self.btn_tgt_down.setEnabled(not busy and not filtering and bool(sel_tgt_slots))

        self.btn_auto_pair.setEnabled(not busy and bool(self.source_files) and bool(self.target_files))
        self.btn_link_selected.setEnabled(
            not busy and len(sel_src_paths) == 1 and len(sel_tgt_paths) == 1
        )
        self.btn_unlink_selected.setEnabled(not busy and bool(sel_queue))
        self.btn_swap_pools.setEnabled(
            not busy and (bool(self.source_files) or bool(self.target_files))
        )
        self.btn_remove_job.setEnabled(not busy and bool(sel_queue))
        self.btn_check_selected.setEnabled(not busy and bool(sel_queue))

    # ------------------------------------------------------------------
    # Context Menus & Explorer Reveal
    # ------------------------------------------------------------------

    @staticmethod
    def _reveal_in_explorer(path: Path | None) -> None:
        if path is None:
            return
        if os.name == "nt":
            if path.exists():
                subprocess.Popen(["explorer", "/select,", str(path)])
            elif path.parent.exists():
                os.startfile(str(path.parent))  # type: ignore[attr-defined]
        else:
            folder = path.parent if path.is_file() else path
            if folder.exists():
                subprocess.Popen(["xdg-open", str(folder)])

    def _show_source_pool_context_menu(self, pos: QPoint) -> None:
        self._show_pool_context_menu("source", self.source_pool_table, pos)

    def _show_target_pool_context_menu(self, pos: QPoint) -> None:
        self._show_pool_context_menu("target", self.target_pool_table, pos)

    def _show_pool_context_menu(self, role: str, table: FilePoolTable, pos: QPoint) -> None:
        row = table.rowAt(pos.y())
        if row >= 0 and row not in table.selected_row_indices():
            table.selectRow(row)
        selected_slots = table.selected_slot_indices()
        if not selected_slots:
            return
        selected_paths = table.selected_paths()

        menu = QMenu(self)
        other_table = self.target_pool_table if role == "source" else self.source_pool_table
        other_files = self.target_files if role == "source" else self.source_files
        filtering = bool(self.filter_edit.text().strip() or self.chk_unpaired_only.isChecked())

        if len(selected_paths) == 1:
            own_path = selected_paths[0]
            other_sel = other_table.selected_paths()
            if len(other_sel) == 1:
                other_p = other_sel[0]
                act_quick = menu.addAction(f"Link with selected: {other_p.name}")
                act_quick.triggered.connect(
                    lambda _c=False, a=own_path, b=other_p: (
                        self.link_files(a, b) if role == "source" else self.link_files(b, a)
                    )
                )

            if other_files:
                link_menu = menu.addMenu("Link with...")
                for cand in other_files[:40]:
                    act = link_menu.addAction(cand.name)
                    act.triggered.connect(
                        lambda _c=False, a=own_path, b=cand: (
                            self.link_files(a, b) if role == "source" else self.link_files(b, a)
                        )
                    )

        has_paired = any(
            0 <= idx < len(self.source_slots)
            and self.source_slots[idx] is not None
            and self.target_slots[idx] is not None
            for idx in selected_slots
        )
        if has_paired:
            act_unlink = menu.addAction("Unlink Pair(s)")
            act_unlink.triggered.connect(lambda: self._unlink_slot_indices(selected_slots))

        if not filtering:
            menu.addSeparator()
            act_up = menu.addAction("Move Up (Alt+Up)")
            act_up.triggered.connect(lambda: self._move_selected_slots(role, -1))
            act_down = menu.addAction("Move Down (Alt+Down)")
            act_down.triggered.connect(lambda: self._move_selected_slots(role, 1))
            act_ins = menu.addAction("Insert Blank Slot Above")
            act_ins.triggered.connect(lambda: self._insert_blank_slot(role, selected_slots[0]))
            act_shift = menu.addAction(f"Delete Slot(s) & Shift Up ({len(selected_slots)})")
            act_shift.triggered.connect(lambda: self._delete_slots_shift_up(role, selected_slots))
            if any(p is None for p in self._slots_for_role(role)):
                act_compact = menu.addAction("Compact (Remove Blank Gaps)")
                act_compact.triggered.connect(lambda: self._compact_blank_slots(role))

        if len(selected_paths) == 1:
            menu.addSeparator()
            act_reveal = menu.addAction("Reveal in Explorer")
            act_reveal.triggered.connect(lambda: self._reveal_in_explorer(selected_paths[0]))

        if selected_paths:
            menu.addSeparator()
            act_rem = menu.addAction(f"Remove File(s) — Leave Blank Slot ({len(selected_paths)})")
            act_rem.triggered.connect(lambda: self._remove_selected_slots_as_blanks(role))

        menu.exec(table.viewport().mapToGlobal(pos))

    def _show_queue_context_menu(self, pos: QPoint) -> None:
        row = self.queue_table.rowAt(pos.y())
        if row >= 0 and row not in self.queue_table.selected_row_indices():
            self.queue_table.selectRow(row)
        rows = self.queue_table.selected_row_indices()
        if not rows:
            return

        menu = QMenu(self)
        runnable_rows = [
            r
            for r in rows
            if 0 <= r < len(self.jobs)
            and self.jobs[r].source_path is not None
            and self.jobs[r].target_path is not None
        ]
        act_run = menu.addAction(f"Run Selected ({len(runnable_rows)})")
        act_run.setEnabled(self._active_batch_worker is None and bool(runnable_rows))
        act_run.triggered.connect(
            lambda: self._run_transfer(dry_run=False, selected_only=True)
        )
        menu.addSeparator()
        act_enable = menu.addAction(f"Enable Selected ({len(rows)})")
        act_enable.triggered.connect(lambda: self._set_jobs_enabled(rows=rows, enabled=True))
        act_disable = menu.addAction(f"Disable Selected ({len(rows)})")
        act_disable.triggered.connect(lambda: self._set_jobs_enabled(rows=rows, enabled=False))

        menu.addSeparator()
        any_unpinned = any(not self.jobs[r].pair_pinned for r in rows if 0 <= r < len(self.jobs))
        act_pin = menu.addAction("Pin / Lock Pair(s)" if any_unpinned else "Unpin Pair(s)")
        act_pin.triggered.connect(lambda: self._set_jobs_pinned(rows, pinned=any_unpinned))

        if len(rows) == 1:
            job = self.jobs[rows[0]]
            menu.addSeparator()
            if job.source_path is not None:
                act_rs = menu.addAction("Reveal Source in Explorer")
                act_rs.triggered.connect(lambda: self._reveal_in_explorer(job.source_path))
            if job.target_path is not None:
                act_rt = menu.addAction("Reveal Target in Explorer")
                act_rt.triggered.connect(lambda: self._reveal_in_explorer(job.target_path))

        menu.addSeparator()
        act_unlink = menu.addAction(f"Unlink Selected ({len(rows)}) — Keep Files")
        act_unlink.triggered.connect(self._unlink_selected_queue_jobs)
        act_rem = menu.addAction(f"Remove Selected Pair(s) ({len(rows)})")
        act_rem.triggered.connect(self._remove_selected_jobs)

        menu.exec(self.queue_table.viewport().mapToGlobal(pos))

    def _set_jobs_pinned(self, rows: list[int], *, pinned: bool) -> None:
        for r in rows:
            if 0 <= r < len(self.jobs):
                job = self.jobs[r]
                job.pair_pinned = pinned
                if job.source_path is not None and job.target_path is not None:
                    pk = (norm_path_key(job.source_path), norm_path_key(job.target_path))
                    if pinned:
                        self._pinned_pairs.add(pk)
                        job.pair_match_kind = PairMatchKind.MANUAL
                        job.pair_confidence = 1.0
                    else:
                        self._pinned_pairs.discard(pk)
                        kind, conf = classify_file_pair(job.source_path, job.target_path)
                        job.pair_match_kind = kind
                        job.pair_confidence = conf
        self._refresh_all_file_views()

    def _set_jobs_enabled(
        self,
        *,
        rows: list[int] | None = None,
        all_rows: bool = False,
        enabled: bool,
    ) -> None:
        target_rows = list(range(len(self.jobs))) if all_rows else (rows or [])
        for r in target_rows:
            if 0 <= r < len(self.jobs):
                self.jobs[r].enabled = enabled
        self._refresh_queue_table()

    def _toggle_selected_jobs_enabled(self) -> None:
        rows = self.queue_table.selected_row_indices()
        if not rows:
            return
        # If any selected row is unchecked, check them all; otherwise uncheck them all
        any_unchecked = any(not self.jobs[r].enabled for r in rows if 0 <= r < len(self.jobs))
        self._set_jobs_enabled(rows=rows, enabled=any_unchecked)

    # ------------------------------------------------------------------
    # Queue Management
    # ------------------------------------------------------------------

    def _current_job(self) -> BatchJob | None:
        if 0 <= self._current_job_index < len(self.jobs):
            return self.jobs[self._current_job_index]
        return None

    def _selected_runnable_jobs(self) -> list[tuple[int, BatchJob]]:
        rows = self.queue_table.selected_row_indices()
        if not rows and 0 <= self._current_job_index < len(self.jobs):
            rows = [self._current_job_index]
        return [
            (r, self.jobs[r])
            for r in rows
            if 0 <= r < len(self.jobs)
            and self.jobs[r].source_path is not None
            and self.jobs[r].target_path is not None
        ]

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
        prev_selected = set(self.queue_table.selected_row_indices())
        self.queue_table.blockSignals(True)
        self.queue_table.setRowCount(len(self.jobs))
        for row, job in enumerate(self.jobs):
            self._populate_queue_row(row, job)
        if 0 <= self._current_job_index < len(self.jobs):
            self.queue_table.setCurrentCell(
                self._current_job_index,
                1,
                QItemSelectionModel.SelectionFlag.NoUpdate,
            )
        for r in prev_selected:
            if 0 <= r < len(self.jobs):
                self.queue_table.selectionModel().select(
                    self.queue_table.model().index(r, 0),
                    QItemSelectionModel.SelectionFlag.Select
                    | QItemSelectionModel.SelectionFlag.Rows,
                )
        self.queue_table.blockSignals(False)
        self.queue_box.setTitle(f"Paired Transfer Queue ({len(self.jobs)})")
        self._apply_queue_row_filter_only()
        self._update_run_actions()

    def _apply_queue_row_filter_only(self) -> None:
        query = self.filter_edit.text().strip().lower()
        unpaired_only = self.chk_unpaired_only.isChecked()
        for row, job in enumerate(self.jobs):
            hidden = False
            if unpaired_only and job.source_path is not None and job.target_path is not None:
                hidden = True
            elif query:
                src_s = str(job.source_path or "").lower()
                tgt_s = str(job.target_path or "").lower()
                match_s = job.pair_match_summary().lower()
                if query not in src_s and query not in tgt_s and query not in match_s:
                    hidden = True
            self.queue_table.setRowHidden(row, hidden)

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

        match_item = QTableWidgetItem(job.pair_match_summary())
        match_color = _MATCH_KIND_COLORS.get(job.pair_match_kind)
        if job.source_path is None or job.target_path is None:
            match_color = _MATCH_KIND_COLORS[PairMatchKind.UNPAIRED]
        if match_color is not None:
            match_item.setForeground(match_color)
        if job.pair_pinned:
            match_item.setToolTip("Pinned manual pair (preserved when re-running Auto-Pair).")

        map_item = QTableWidgetItem(job.mapping_summary())

        eff_in_place = self._effective_job_in_place(job)
        eff_backup = self._effective_job_backup(job)
        if eff_in_place:
            out_text = "<overwrite target (.bak)>" if eff_backup else "<overwrite target>"
            if job.target_path:
                out_tip = (
                    f"{job.target_path} (creates .bak backup)"
                    if eff_backup
                    else f"{job.target_path} (direct overwrite, no backup)"
                )
            else:
                out_tip = ""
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
        self.queue_table.setItem(row, 3, match_item)
        self.queue_table.setItem(row, 4, map_item)
        self.queue_table.setItem(row, 5, out_item)
        self.queue_table.setItem(row, 6, status_item)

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
            self._select_job(current_row, sync_selection=False)

    def _select_job(
        self, row: int, *, inspect_files: bool = True, sync_selection: bool = True
    ) -> None:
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
            self.src_edit.clear()
            self.tgt_edit.clear()
            self.src_edit.blockSignals(False)
            self.tgt_edit.blockSignals(False)
            self._sync_output_controls()
            for cat, chk in self.cat_checks.items():
                chk.setText(_CATEGORY_LABELS[cat])
            self._clear_report_view()
            self._update_run_actions()
            return

        self._current_job_index = row
        if sync_selection:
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
        self.src_edit.setText(str(job.source_path) if job.source_path else "")
        self.tgt_edit.setText(str(job.target_path) if job.target_path else "")
        self.src_edit.blockSignals(False)
        self.tgt_edit.blockSignals(False)
        self._sync_output_controls()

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
        scan = dlg.discovered_scan()
        if not scan.source_files and not scan.target_files:
            QMessageBox.information(
                self,
                "No Supported Files",
                "No supported PDF or bundle files were found in the selected folders.",
            )
            return
        if dlg.src_dir_edit.text().strip():
            self.settings.last_source_dir = dlg.src_dir_edit.text().strip()
        if dlg.tgt_dir_edit.text().strip():
            self.settings.last_target_dir = dlg.tgt_dir_edit.text().strip()
        if dlg.out_dir_edit.text().strip():
            self.settings.last_output_dir = dlg.out_dir_edit.text().strip()
        self.settings.default_batch_mapping_mode = str(dlg.mode_combo.currentData())

        added_src, added_tgt, added_pairs = self.add_folder_pair_scan(scan)
        if added_src == 0 and added_tgt == 0:
            self.statusBar().showMessage("All files from the selected folders are already loaded.")
        else:
            unpaired_src = max(0, added_src - added_pairs)
            unpaired_tgt = max(0, added_tgt - added_pairs)
            msg = (
                f"Added {added_src} source file(s) and {added_tgt} target PDF(s) — "
                f"{added_pairs} pair(s) aligned"
            )
            if unpaired_src or unpaired_tgt:
                msg += f" ({unpaired_src} unpaired source, {unpaired_tgt} unpaired target)"
            self.statusBar().showMessage(msg + ".")

    def add_folder_pair_scan(self, scan: FolderPairScan) -> tuple[int, int, int]:
        """Load all discovered source and target files from a folder pair scan.

        Matched pairs are appended as aligned rows (preserving their output path and
        mapping settings), followed by unpaired source files as ``(src, None)`` rows
        and unpaired target PDFs as ``(None, tgt)`` rows. Existing paths are
        deduplicated so files are never added twice.

        Returns ``(added_sources, added_targets, added_pairs)``.
        """
        self._normalize_slots()
        existing_src = {
            norm_path_key(p) for p in self.source_slots if p is not None
        }
        existing_tgt = {
            norm_path_key(p) for p in self.target_slots if p is not None
        }

        start_job_idx = len(self.jobs)
        added_sources = 0
        added_targets = 0
        added_pairs = 0
        extra_unpaired_src: list[Path] = []
        extra_unpaired_tgt: list[Path] = []

        for job in scan.paired_jobs:
            if job.source_path is None or job.target_path is None:
                continue
            sk = norm_path_key(job.source_path)
            tk = norm_path_key(job.target_path)
            src_new = sk not in existing_src
            tgt_new = tk not in existing_tgt
            if src_new and tgt_new:
                existing_src.add(sk)
                existing_tgt.add(tk)
                self.source_slots.append(job.source_path)
                self.target_slots.append(job.target_path)
                if job.pair_pinned:
                    self._pinned_pairs.add((sk, tk))
                self.jobs.append(job)
                added_sources += 1
                added_targets += 1
                added_pairs += 1
            elif src_new:
                extra_unpaired_src.append(job.source_path)
            elif tgt_new:
                extra_unpaired_tgt.append(job.target_path)

        for src_path in [*extra_unpaired_src, *scan.unpaired_sources]:
            sk = norm_path_key(src_path)
            if sk in existing_src:
                continue
            existing_src.add(sk)
            self.source_slots.append(src_path)
            self.target_slots.append(None)
            added_sources += 1

        for tgt_path in [*extra_unpaired_tgt, *scan.unpaired_targets]:
            tk = norm_path_key(tgt_path)
            if tk in existing_tgt:
                continue
            existing_tgt.add(tk)
            self.source_slots.append(None)
            self.target_slots.append(tgt_path)
            added_targets += 1

        if added_sources or added_targets or added_pairs:
            self._refresh_all_file_views()
            if self._current_job_index < 0 and added_pairs > 0:
                self._select_job(start_job_idx)
            else:
                self._update_run_actions()

        return added_sources, added_targets, added_pairs

    def add_jobs(self, new_jobs: list[BatchJob]) -> None:
        """Append ``new_jobs`` as aligned rows in Source/Target slots and the queue."""
        if not new_jobs:
            return
        self._normalize_slots()
        start_idx = len(self.jobs)
        for job in new_jobs:
            self.source_slots.append(job.source_path)
            self.target_slots.append(job.target_path)
            if job.pair_pinned and job.source_path is not None and job.target_path is not None:
                self._pinned_pairs.add(
                    (norm_path_key(job.source_path), norm_path_key(job.target_path))
                )
        self.jobs.extend(new_jobs)
        self._refresh_all_file_views()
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
        self.source_slots = [j.source_path for j in self.jobs]
        self.target_slots = [j.target_path for j in self.jobs]
        self._pinned_pairs = {
            (norm_path_key(j.source_path), norm_path_key(j.target_path))
            for j in self.jobs
            if j.pair_pinned and j.source_path is not None and j.target_path is not None
        }
        self._current_job_index = -1
        self._refresh_all_file_views()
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
        if self.chk_in_place.isChecked():
            self.chk_in_place.setChecked(False)
        else:
            self._refresh_queue_table()
            self._sync_output_controls()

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

    def _remove_selected_jobs(self) -> None:
        rows = self.queue_table.selected_row_indices()
        if not rows:
            if 0 <= self._current_job_index < len(self.jobs):
                rows = [self._current_job_index]
            else:
                return
        first_removed = rows[0]
        for r in reversed(rows):
            if 0 <= r < len(self.jobs):
                job = self.jobs.pop(r)
                slot_idx = self._find_slot_for_job(job)
                if slot_idx >= 0:
                    self.source_slots[slot_idx] = None
                    self.target_slots[slot_idx] = None
                if job.source_path is not None and job.target_path is not None:
                    self._pinned_pairs.discard(
                        (norm_path_key(job.source_path), norm_path_key(job.target_path))
                    )
        self._normalize_slots()
        self._current_job_index = -1
        self._refresh_all_file_views()
        if self.jobs:
            self._select_job(min(first_removed, len(self.jobs) - 1))
        else:
            self._select_job(-1, inspect_files=False)
        self.statusBar().showMessage(f"Removed {len(rows)} pair(s) from queue.")

    # Backward-compatible alias
    _remove_selected_job = _remove_selected_jobs

    def _clear_all_jobs(self) -> None:
        self.source_slots.clear()
        self.target_slots.clear()
        self._pinned_pairs.clear()
        self.jobs.clear()
        self._current_job_index = -1
        self._refresh_all_file_views()
        self._select_job(-1, inspect_files=False)

    def _update_run_actions(self) -> None:
        busy = self._active_batch_worker is not None
        enabled_count = sum(
            1
            for j in self.jobs
            if j.enabled and j.source_path is not None and j.target_path is not None
        )
        failed_count = sum(1 for j in self.jobs if j.status == BatchJobStatus.FAILED)
        selected_count = len(self._selected_runnable_jobs())

        self.act_dry_run.setEnabled(not busy and len(self.jobs) > 0)
        self.act_transfer.setEnabled(not busy and len(self.jobs) > 0)
        self.act_transfer.setText(
            f"Run Batch ({enabled_count})" if enabled_count > 1 else "Run Transfer"
        )
        self.act_run_selected.setEnabled(not busy and selected_count > 0)
        self.act_run_selected.setText(
            f"Run Selected ({selected_count})" if selected_count > 0 else "Run Selected"
        )
        self.act_cancel.setEnabled(busy)

        for btn in (
            self.btn_add_src_files,
            self.btn_add_src_folder,
            self.btn_add_tgt_files,
            self.btn_add_tgt_folder,
            self.btn_batch_menu,
            self.btn_check_all,
            self.btn_uncheck_all,
            self.btn_clear_jobs,
        ):
            btn.setEnabled(not busy)
        self.act_retry_failed.setEnabled(not busy and failed_count > 0)
        self._update_pairing_buttons()

    # ------------------------------------------------------------------
    # Window-Level Fallback Drag & Drop and File Loading
    # ------------------------------------------------------------------

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # type: ignore[override]
        if has_external_paths_in_mime(event.mimeData()):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:  # type: ignore[override]
        """Fallback handler when files/folders are dropped outside Source/Target boxes."""
        paths = extract_paths_from_mime(event.mimeData())
        if not paths:
            return

        dirs = [p for p in paths if p.is_dir()]
        files = [p for p in paths if p.is_file()]

        # 2 folders dropped on window chrome -> offer FolderPairDialog prefilled
        if len(dirs) >= 2 and not files:
            self._add_folders_dialog(source_dir=str(dirs[0]), target_dir=str(dirs[1]))
            event.acceptProposedAction()
            return

        # Separate bundles (always source) from PDFs/folders
        bundle_files = [
            p for p in files if is_supported_source_file(p) and not is_supported_target_file(p)
        ]
        other_paths = [p for p in paths if p not in bundle_files]
        if bundle_files:
            self.add_source_files(bundle_files)

        if not other_paths:
            event.acceptProposedAction()
            return

        # Route remaining PDFs/folders cleanly — NEVER alternate source/target!
        if not self.source_files:
            self.add_source_files(other_paths)
        elif not self.target_files:
            self.add_target_files(other_paths)
        else:
            box = QMessageBox(self)
            box.setWindowTitle("Add Dropped Files")
            box.setText(
                f"Add {len(other_paths)} dropped item(s) to Source Files or Target Files?"
            )
            btn_src = box.addButton("Source Files", QMessageBox.ButtonRole.AcceptRole)
            btn_tgt = box.addButton("Target Files", QMessageBox.ButtonRole.AcceptRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.exec()
            if box.clickedButton() is btn_src:
                self.add_source_files(other_paths)
            elif box.clickedButton() is btn_tgt:
                self.add_target_files(other_paths)
        event.acceptProposedAction()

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

    def _effective_job_in_place(self, job: BatchJob | None) -> bool:
        if job is not None and job.in_place_override is not None:
            return job.in_place_override
        return self.chk_in_place.isChecked()

    def _effective_job_backup(self, job: BatchJob | None) -> bool:
        if job is not None and job.create_backup_override is not None:
            return job.create_backup_override
        return self.chk_backup.isChecked()

    def _sync_output_controls(self) -> None:
        self.chk_backup.setEnabled(self.chk_in_place.isChecked())
        cur = self._current_job()
        eff_in_place = self._effective_job_in_place(cur)
        eff_backup = self._effective_job_backup(cur)
        self.out_edit.setEnabled(not eff_in_place)
        self.btn_out.setEnabled(not eff_in_place)

        self.out_edit.blockSignals(True)
        if eff_in_place:
            self.out_edit.clear()
            suffix = "creates .bak backup" if eff_backup else "no backup file"
            tgt = cur.target_path if cur is not None else self.target_path
            if tgt is not None:
                self.out_edit.setPlaceholderText(f"Overwrites {tgt.name} ({suffix})")
            else:
                self.out_edit.setPlaceholderText(f"Overwrites target PDF ({suffix})")
        else:
            self.out_edit.setPlaceholderText("Output PDF (defaults to <target>_cloned.pdf)")
            if cur is not None and cur.output_path is not None:
                self.out_edit.setText(str(cur.output_path))
            else:
                tgt = cur.target_path if cur is not None else self.target_path
                if tgt is not None:
                    self.out_edit.setText(str(default_output_path(tgt)))
                else:
                    self.out_edit.clear()
        self.out_edit.blockSignals(False)

    def _on_in_place_toggled(self, _checked: bool) -> None:
        self._mark_completed_jobs_pending(refresh=False)
        self._sync_output_controls()
        self._update_settings_summary()
        self._refresh_queue_table()

    def _on_backup_toggled(self, _checked: bool) -> None:
        self._sync_output_controls()
        self._update_settings_summary()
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

    def _sync_current_job_to_slots(self, job: BatchJob) -> None:
        """Ensure manual edits via load_source / load_target / clear stay synced in slots."""
        self._normalize_slots()
        idx = self._current_job_index
        if idx < 0:
            return
        while len(self.source_slots) <= idx:
            self.source_slots.append(None)
        while len(self.target_slots) <= idx:
            self.target_slots.append(None)
        self.source_slots[idx] = job.source_path
        self.target_slots[idx] = job.target_path
        self._normalize_slots()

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
            self._sync_current_job_to_slots(cur)
            self._refresh_all_file_views()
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
            self._sync_current_job_to_slots(cur)
            self._refresh_all_file_views()
        if clear_text:
            self.tgt_edit.clear()
        self._sync_output_controls()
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
        if job.target_path is not None:
            job.pair_match_kind = PairMatchKind.MANUAL
            job.pair_pinned = True
            self._pinned_pairs.add((norm_path_key(path), norm_path_key(job.target_path)))
        self._sync_current_job_to_slots(job)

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
        self._refresh_all_file_views()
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
        if job.source_path is not None:
            job.pair_match_kind = PairMatchKind.MANUAL
            job.pair_pinned = True
            self._pinned_pairs.add((norm_path_key(job.source_path), norm_path_key(path)))
        self._sync_current_job_to_slots(job)

        self.target_path = path
        self.target_password = password
        self.target_info = None
        self.tgt_edit.blockSignals(True)
        self.tgt_edit.setText(str(path))
        self.tgt_edit.blockSignals(False)
        self._sync_output_controls()
        self.settings.last_target_dir = str(path.parent)
        self.settings.record_recent("target", str(path))
        self._refresh_all_file_views()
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
        self._update_settings_summary()
        self._refresh_previews()
        self._mark_completed_jobs_pending()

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
            create_backup=self.chk_backup.isChecked(),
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
            if (
                self.mapping is not None
                and cur.mapping is None
                and cur.mapping_mode == BatchMappingMode.IDENTITY
            ):
                cur.mapping = self.mapping

        indexed_jobs: list[tuple[int, BatchJob]] = []
        if selected_only:
            indexed_jobs = self._selected_runnable_jobs()
            if not indexed_jobs:
                QMessageBox.information(
                    self,
                    "Missing Files",
                    "Please select one or more pairs with both Source and Target files.",
                )
                return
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
            if (
                cur.source_path is not None
                and cur.source_path.is_file()
                and self.source_info is not None
            ):
                self.preview_widget.set_source(
                    cur.source_path,
                    cur.source_password,
                    self.source_info.page_geometries,
                    self.source_info.links,
                    self.source_info.annotations,
                    self.source_info.outline,
                )
            if (
                cur.target_path is not None
                and cur.target_path.is_file()
                and self.target_info is not None
            ):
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
                    "Dry run complete."
                    if res.report.dry_run
                    else f"Saved: {res.report.output_path}"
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
