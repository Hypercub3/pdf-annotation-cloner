"""Dialogs for batch folder pairing and queue management."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from pdf_cloner.engine import FolderPairScan, scan_folder_pair
from pdf_cloner.models import BatchJob, BatchMappingMode


class FolderPairDialog(QDialog):
    """Dialog to pair matching PDFs/bundles between Source and Target folders."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        source_dir: str = "",
        target_dir: str = "",
        output_dir: str = "",
        default_mode: str = "identity",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add Folder Pairs to Queue")
        self.resize(600, 320)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.src_dir_edit = QLineEdit(source_dir)
        self.src_dir_edit.textChanged.connect(self._update_preview)
        btn_src = QPushButton("Browse...")
        btn_src.clicked.connect(lambda: self._browse_dir(self.src_dir_edit, "Select Source Folder"))
        src_row = QHBoxLayout()
        src_row.addWidget(self.src_dir_edit, 1)
        src_row.addWidget(btn_src)
        form.addRow("Source Folder:", src_row)

        self.tgt_dir_edit = QLineEdit(target_dir)
        self.tgt_dir_edit.textChanged.connect(self._update_preview)
        btn_tgt = QPushButton("Browse...")
        btn_tgt.clicked.connect(lambda: self._browse_dir(self.tgt_dir_edit, "Select Target Folder"))
        tgt_row = QHBoxLayout()
        tgt_row.addWidget(self.tgt_dir_edit, 1)
        tgt_row.addWidget(btn_tgt)
        form.addRow("Target Folder:", tgt_row)

        self.out_dir_edit = QLineEdit(output_dir)
        self.out_dir_edit.setPlaceholderText("Leave blank for <target>_cloned.pdf or Overwrite Target")
        self.out_dir_edit.textChanged.connect(self._update_preview)
        btn_out = QPushButton("Browse...")
        btn_out.clicked.connect(lambda: self._browse_dir(self.out_dir_edit, "Select Output Folder"))
        out_row = QHBoxLayout()
        out_row.addWidget(self.out_dir_edit, 1)
        out_row.addWidget(btn_out)
        form.addRow("Output Folder (optional):", out_row)

        self.chk_recursive = QCheckBox("Include subfolders (recursive)")
        self.chk_recursive.toggled.connect(self._update_preview)
        form.addRow("", self.chk_recursive)

        self.chk_bundles = QCheckBox("Include portable bundles (.pdfclone.zip / .json / .xfdf)")
        self.chk_bundles.setChecked(True)
        self.chk_bundles.toggled.connect(self._update_preview)
        form.addRow("", self.chk_bundles)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("1:1 Identity", BatchMappingMode.IDENTITY.value)
        self.mode_combo.addItem("Auto-Match (Visual + Text)", BatchMappingMode.AUTO_MATCH.value)
        self.mode_combo.addItem("Global Page Offset", BatchMappingMode.OFFSET.value)
        self.mode_combo.addItem("Range Rules", BatchMappingMode.RANGES.value)
        idx = self.mode_combo.findData(default_mode)
        if idx >= 0:
            self.mode_combo.setCurrentIndex(idx)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        form.addRow("Default Page Mapping:", self.mode_combo)

        self.offset_spin = QSpinBox()
        self.offset_spin.setRange(-5000, 5000)
        self.offset_label = QLabel("Offset:")
        form.addRow(self.offset_label, self.offset_spin)

        self.ranges_edit = QLineEdit()
        self.ranges_edit.setPlaceholderText("e.g. 1-12->1-12, 13-400->15-402")
        self.ranges_label = QLabel("Ranges:")
        form.addRow(self.ranges_label, self.ranges_edit)

        layout.addLayout(form)

        self.preview_label = QLabel("No PDF or bundle files found")
        self.preview_label.setWordWrap(True)
        layout.addWidget(self.preview_label)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText("Add to Queue")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._on_mode_changed()
        self._update_preview()

    def _browse_dir(self, edit: QLineEdit, title: str) -> None:
        chosen = QFileDialog.getExistingDirectory(self, title, edit.text().strip())
        if chosen:
            edit.setText(chosen)

    def _on_mode_changed(self) -> None:
        mode = BatchMappingMode(str(self.mode_combo.currentData()))
        is_offset = mode == BatchMappingMode.OFFSET
        is_ranges = mode == BatchMappingMode.RANGES
        self.offset_label.setVisible(is_offset)
        self.offset_spin.setVisible(is_offset)
        self.ranges_label.setVisible(is_ranges)
        self.ranges_edit.setVisible(is_ranges)

    def _update_preview(self) -> None:
        scan = self.discovered_scan()
        n_src = len(scan.source_files)
        n_tgt = len(scan.target_files)
        if n_src == 0 and n_tgt == 0:
            self.preview_label.setText("No PDF or bundle files found")
            return
        self.preview_label.setText(
            f"Found {n_src} source file(s), {n_tgt} target PDF(s) — "
            f"{len(scan.paired_jobs)} auto-matched pair(s) "
            f"({len(scan.unpaired_sources)} unpaired source, "
            f"{len(scan.unpaired_targets)} unpaired target)"
        )

    def discovered_scan(self) -> FolderPairScan:
        src = self.src_dir_edit.text().strip()
        tgt = self.tgt_dir_edit.text().strip()
        if not src or not tgt:
            return FolderPairScan([], [], [], [], [])
        out = self.out_dir_edit.text().strip() or None
        mode = BatchMappingMode(str(self.mode_combo.currentData()))
        return scan_folder_pair(
            Path(src),
            Path(tgt),
            Path(out) if out else None,
            recursive=self.chk_recursive.isChecked(),
            include_bundles=self.chk_bundles.isChecked(),
            mapping_mode=mode,
            offset=self.offset_spin.value(),
            ranges=self.ranges_edit.text().strip(),
        )

    def discovered_jobs(self) -> list[BatchJob]:
        return self.discovered_scan().paired_jobs
