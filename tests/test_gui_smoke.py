"""Offscreen PySide6 GUI smoke tests."""

from __future__ import annotations

import os
import time
from pathlib import Path

from PySide6.QtCore import QByteArray, QItemSelectionModel, QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QKeyEvent
from PySide6.QtWidgets import QApplication, QHeaderView

from pdf_cloner.engine import load_manifest, save_manifest
from pdf_cloner.gui.main_window import MainWindow
from pdf_cloner.gui.resources import load_app_icon
from pdf_cloner.gui.widgets import FILENAME_W_MIME, SHELL_IDLIST_MIME, extract_paths_from_mime
from pdf_cloner.matcher import build_offset_mapping
from pdf_cloner.models import (
    BatchJob,
    BatchJobStatus,
    BatchMappingMode,
    PairMatchKind,
    TransferCategory,
)


def test_gui_smoke_offscreen(
    monkeypatch, sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PDF_CLONER_HOME", str(tmp_path))

    app = QApplication.instance() or QApplication([])
    src, tgt = sample_book_pair

    assert not load_app_icon().isNull()

    win = MainWindow()
    assert not win.windowIcon().isNull()
    win.load_source(src)
    win.load_target(tgt)

    # Process events briefly for background InspectWorkers to finish
    for _ in range(50):
        app.processEvents()
        if win.source_info is not None and win.target_info is not None:
            break

    assert win.source_info is not None
    assert win.target_info is not None

    win.mapping = build_offset_mapping(6, 7, offset=1)
    win._populate_mapping_table()
    win._refresh_previews()
    win.preview_widget.jump_to_source_page(3)

    assert win.outline_tree.topLevelItemCount() == 2
    assert win.labels_table.rowCount() == 7

    win.close()
    assert (tmp_path / "config" / "settings.json").is_file()


def test_gui_manual_edit_source_and_target(
    monkeypatch, sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PDF_CLONER_HOME", str(tmp_path))

    app = QApplication.instance() or QApplication([])
    src, tgt = sample_book_pair

    win = MainWindow()
    assert not win.src_edit.isReadOnly()
    assert not win.tgt_edit.isReadOnly()

    win.src_edit.setText(f'"{src}"')
    win.src_edit.editingFinished.emit()
    for _ in range(100):
        app.processEvents()
        if win.source_info is not None:
            break
        time.sleep(0.02)
    assert win.source_path == src
    assert win.src_edit.text() == str(src)
    assert win.source_info is not None

    win.tgt_edit.setText(f'  "{tgt}"  ')
    win.tgt_edit.editingFinished.emit()
    for _ in range(100):
        app.processEvents()
        if win.target_info is not None:
            break
        time.sleep(0.02)
    assert win.target_path == tgt
    assert win.tgt_edit.text() == str(tgt)
    assert win.target_info is not None
    assert win.out_edit.text().endswith("_cloned.pdf")

    win.src_edit.setText(str(tmp_path / "missing.pdf"))
    win.src_edit.editingFinished.emit()
    assert win.source_path is None
    assert win.source_info is None
    assert "not found" in win.statusBar().currentMessage().lower()

    win.tgt_edit.setText("")
    win.tgt_edit.editingFinished.emit()
    assert win.target_path is None
    assert win.target_info is None

    win.close()


def test_gui_batch_queue_workflow(
    monkeypatch, sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PDF_CLONER_HOME", str(tmp_path))

    app = QApplication.instance() or QApplication([])
    src, tgt = sample_book_pair

    tgt2 = tmp_path / "Book2.pdf"
    tgt2.write_bytes(tgt.read_bytes())
    out1 = tmp_path / "out1.pdf"
    out2 = tmp_path / "out2.pdf"

    win = MainWindow()
    win.add_jobs(
        [
            BatchJob(
                source_path=src,
                target_path=tgt,
                output_path=out1,
                mapping_mode=BatchMappingMode.OFFSET,
                offset=1,
            ),
            BatchJob(
                source_path=src,
                target_path=tgt2,
                output_path=out2,
                mapping_mode=BatchMappingMode.IDENTITY,
            ),
        ]
    )

    assert win.queue_table.rowCount() == 2
    assert win.act_transfer.text() == "Run Batch (2)"

    # Wait for first row's lazy InspectWorkers
    for _ in range(100):
        app.processEvents()
        if win.source_info is not None and win.target_info is not None:
            break
        time.sleep(0.02)
    assert win.source_info is not None
    assert win.target_info is not None

    # Switch to second row and verify independent state
    win._select_job(1)
    assert win._current_job_index == 1
    assert win.target_path == tgt2
    for _ in range(100):
        app.processEvents()
        if win.source_info is not None and win.target_info is not None:
            break
        time.sleep(0.02)
    assert win.target_info is not None

    # Run full batch via UI action
    win._run_transfer(dry_run=False)
    for _ in range(200):
        app.processEvents()
        if win._active_batch_worker is None:
            break
        time.sleep(0.02)

    assert win._active_batch_worker is None
    assert win.jobs[0].status == BatchJobStatus.DONE
    assert win.jobs[1].status == BatchJobStatus.DONE
    assert out1.is_file()
    assert out2.is_file()

    # Manifest save/load roundtrip
    manifest_file = tmp_path / "queue_manifest.json"
    save_manifest(win.jobs, manifest_file)
    reloaded = load_manifest(manifest_file)
    assert len(reloaded) == 2
    assert reloaded[0].mapping_mode == BatchMappingMode.OFFSET
    assert reloaded[0].offset == 1

    win.close()


def _make_drop_event(paths: list[Path]) -> tuple[QDropEvent, QMimeData]:
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    ev = QDropEvent(
        QPointF(10.0, 10.0),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    return ev, mime


def test_gui_drag_drop_pools_auto_pair_manual_link_and_multiselect_remove(
    monkeypatch, sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PDF_CLONER_HOME", str(tmp_path / "home"))

    app = QApplication.instance() or QApplication([])
    src_sample, tgt_sample = sample_book_pair

    src_dir = tmp_path / "sources"
    src_sub = src_dir / "nested"
    tgt_dir = tmp_path / "targets"
    src_sub.mkdir(parents=True)
    tgt_dir.mkdir(parents=True)

    s1 = src_dir / "Alpha Guide (Finished).pdf"
    s2 = src_dir / "Beta Handbook - Extended Edition (Finished).pdf"
    s3 = src_sub / "Gamma Manual.pdf"
    s4 = src_dir / "Delta Standalone.pdf"
    ignored = src_dir / "readme.txt"

    t1 = tgt_dir / "Alpha Guide.pdf"
    t2 = tgt_dir / "Beta Handbook.pdf"
    t3 = tgt_dir / "Gamma Manual.pdf"
    t4 = tgt_dir / "Omega Target.pdf"

    for p in (s1, s2, s3, s4):
        p.write_bytes(src_sample.read_bytes())
    ignored.write_text("not a pdf", encoding="utf-8")
    for p in (t1, t2, t3, t4):
        p.write_bytes(tgt_sample.read_bytes())

    win = MainWindow()

    # Side-by-side 2-column unpaired pool boxes (File, Folder) with full path in tooltips
    assert win.source_pool_table.columnCount() == 2
    assert win.target_pool_table.columnCount() == 2

    # Drop a folder (with nested PDF + unsupported txt) into Unpaired Sources
    ev_src, _mime_src = _make_drop_event([src_dir])
    win.source_pool_table.dropEvent(ev_src)
    assert len(win.unpaired_sources) == 4
    assert len(win.source_files) == 4
    assert win.source_pool_table.rowCount() == 4
    assert win.target_pool_table.rowCount() == 0
    assert win.source_pool_table.item(0, 0).toolTip() == str(win.unpaired_sources[0])
    # Must NOT have alternated source files into targets or auto-paired silently
    assert len(win.target_files) == 0
    assert len(win.jobs) == 0

    # Drop all 4 target PDFs in scrambled order into Unpaired Targets:
    # stays in unpaired pool until Auto-Pair, Pair in Order, or Link is triggered
    ev_tgt, _mime_tgt = _make_drop_event([t4, t3, t2, t1])
    win.target_pool_table.dropEvent(ev_tgt)
    assert win.unpaired_targets == [t4, t3, t2, t1]
    assert len(win.target_files) == 4
    assert len(win.jobs) == 0

    # Reordering within Unpaired Targets (Move Up / Move Down) updates pool order cleanly
    win._select_pool_indices("target", [1])
    win.btn_tgt_up.click()
    assert win.unpaired_targets[:2] == [t3, t4]
    win.btn_tgt_down.click()
    assert win.unpaired_targets[:2] == [t4, t3]

    # Clicking Auto-Pair moves matched pairs into Paired Transfer Queue, leaving only unmatched files in top pools
    win.btn_auto_pair.click()
    assert len(win.jobs) == 3
    assert win.unpaired_sources == [s4]
    assert win.unpaired_targets == [t4]
    assert win.source_pool_table.rowCount() == 1
    assert win.target_pool_table.rowCount() == 1
    by_src = {j.source_path: j for j in win.jobs}
    assert by_src[s1].target_path == t1
    assert by_src[s1].pair_match_kind == PairMatchKind.NORMALIZED
    assert by_src[s2].target_path == t2
    assert by_src[s2].pair_match_kind == PairMatchKind.FUZZY
    assert by_src[s3].target_path == t3
    assert by_src[s3].pair_match_kind == PairMatchKind.EXACT

    # Pair in Order pairs remaining unpaired files (s4 <-> t4) and empties both unpaired pools
    win.btn_pair_in_order.click()
    assert len(win.jobs) == 4
    assert win.unpaired_sources == []
    assert win.unpaired_targets == []
    assert win.jobs[3].source_path == s4 and win.jobs[3].target_path == t4

    # Unlink row 3 (s4 <-> t4): moves both files back to Unpaired Sources and Unpaired Targets
    win.queue_table.clearSelection()
    win.queue_table.selectRow(3)
    win.btn_unlink_selected.click()
    assert len(win.jobs) == 3
    assert win.unpaired_sources == [s4]
    assert win.unpaired_targets == [t4]
    assert s4 in win.source_files and t4 in win.target_files

    # Manual link pairs & pins s4 with t4, moving them out of unpaired pools into the queue
    win.link_files(s4, t4)
    assert len(win.jobs) == 4
    assert win.unpaired_sources == []
    assert win.unpaired_targets == []
    by_src = {j.source_path: j for j in win.jobs}
    assert by_src[s4].target_path == t4
    assert by_src[s4].pair_pinned is True
    assert by_src[s4].pair_match_kind == PairMatchKind.MANUAL

    # Batch Run toggle helpers: Uncheck All, then Check Selected on 2 rows
    win.btn_uncheck_all.click()
    assert all(not j.enabled for j in win.jobs)
    win.queue_table.clearSelection()
    for r in (0, 2):
        win.queue_table.selectionModel().select(
            win.queue_table.model().index(r, 0),
            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
        )
    win.btn_check_selected.click()
    assert win.jobs[0].enabled is True
    assert win.jobs[1].enabled is False
    assert win.jobs[2].enabled is True
    assert win.jobs[3].enabled is False

    # Unlink rows 0 & 1 back into unpaired pools, then Delete key removes them from Unpaired Sources without affecting remaining pairs
    win.queue_table.clearSelection()
    for r in (0, 1):
        win.queue_table.selectionModel().select(
            win.queue_table.model().index(r, 0),
            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
        )
    win.btn_unlink_selected.click()
    assert len(win.jobs) == 2
    assert len(win.unpaired_sources) == 2
    assert len(win.unpaired_targets) == 2

    win._select_pool_indices("source", [0, 1])
    del_ev = QKeyEvent(
        QKeyEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier
    )
    win.source_pool_table.keyPressEvent(del_ev)
    assert win.unpaired_sources == []
    assert len(win.unpaired_targets) == 2
    assert len(win.jobs) == 2

    # Dropping a new source file adds to Unpaired Sources; cross-box drop pairs it with unpaired target 0
    new_src = tmp_path / "Replacement.pdf"
    new_src.write_bytes(src_sample.read_bytes())
    win.add_source_files([new_src])
    assert win.unpaired_sources == [new_src]
    win._on_cross_box_drop("source", 0, 0)
    assert win.unpaired_sources == []
    assert len(win.unpaired_targets) == 1
    assert len(win.jobs) == 3

    # Multi-select Remove in Paired Queue removes both selected rows
    win.queue_table.clearSelection()
    for r in (0, 2):
        win.queue_table.selectionModel().select(
            win.queue_table.model().index(r, 0),
            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
        )
    win.btn_remove_job.click()
    assert len(win.jobs) == 1

    # Swap Sources <-> Targets swaps remaining files cleanly across both unpaired pools and paired queue
    prev_src_count = len(win.source_files)
    prev_tgt_count = len(win.target_files)
    win.btn_swap_pools.click()
    assert len(win.source_files) == prev_tgt_count
    assert len(win.target_files) == prev_src_count

    app.processEvents()
    win.close()


def test_gui_resizable_headers_double_click_fit_and_persistence(
    monkeypatch, sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PDF_CLONER_HOME", str(tmp_path / "home"))

    app = QApplication.instance() or QApplication([])
    src_sample, _ = sample_book_pair

    long_pdf = tmp_path / ("A_Very_Long_Book_Title_For_Header_Fit_Testing_" * 2 + ".pdf")
    long_pdf.write_bytes(src_sample.read_bytes())

    win = MainWindow()
    win.add_source_files([long_pdf])

    # Every table/tree must allow interactive resizing on all columns
    for view in (
        win.source_pool_table,
        win.target_pool_table,
        win.queue_table,
        win.map_table,
        win.outline_tree,
        win.labels_table,
        win.report_table,
    ):
        header = view.horizontalHeader() if hasattr(view, "horizontalHeader") else view.header()
        for col in range(header.count()):
            assert header.sectionResizeMode(col) == QHeaderView.ResizeMode.Interactive

    # Shrink column 0, then trigger header divider double-click to fit content
    src_hdr = win.source_pool_table.horizontalHeader()
    src_hdr.resizeSection(0, 45)
    assert src_hdr.sectionSize(0) == 45
    src_hdr.sectionHandleDoubleClicked.emit(0)
    fitted_width = src_hdr.sectionSize(0)
    assert fitted_width > 120

    # Collapse settings and resize splitters, then persist & verify restoration
    win.settings_section.set_collapsed(True)
    assert win.settings_section.is_collapsed() is True
    win.chk_recursive_drop.setChecked(False)
    win.close()

    win2 = MainWindow()
    assert win2.settings_section.is_collapsed() is True
    assert win2.chk_recursive_drop.isChecked() is False
    assert win2.source_pool_table.horizontalHeader().sectionSize(0) == fitted_width
    app.processEvents()
    win2.close()


def test_gui_windows_long_path_mime_fallbacks(
    monkeypatch, sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    """Verify drops still work when Windows CF_HDROP fails (>260 char paths) and only FileNameW/Shell IDList Array exist."""
    import sys

    if sys.platform != "win32":
        return

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PDF_CLONER_HOME", str(tmp_path / "home"))

    app = QApplication.instance() or QApplication([])
    src_sample, _ = sample_book_pair
    sample_pdf = tmp_path / "Book_Fallback.pdf"
    sample_pdf.write_bytes(src_sample.read_bytes())

    # 1. FileNameW fallback (no urls in QMimeData)
    mime_fnw = QMimeData()
    raw_fnw = (str(sample_pdf) + "\x00").encode("utf-16-le")
    mime_fnw.setData(FILENAME_W_MIME, QByteArray(raw_fnw))
    assert not mime_fnw.hasUrls()
    assert extract_paths_from_mime(mime_fnw) == [sample_pdf]

    # 2. Shell IDList Array (CIDA) fallback built via Win32 SHParseDisplayName
    import ctypes
    import struct
    from ctypes import wintypes

    shell32 = ctypes.windll.shell32
    ole32 = ctypes.windll.ole32
    shell32.SHParseDisplayName.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
    ]
    shell32.SHParseDisplayName.restype = ctypes.c_long
    shell32.ILGetSize.argtypes = [ctypes.c_void_p]
    shell32.ILGetSize.restype = wintypes.UINT
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]

    pidl = ctypes.c_void_p()
    sfgao = wintypes.ULONG()
    hr = shell32.SHParseDisplayName(str(sample_pdf), None, ctypes.byref(pidl), 0, ctypes.byref(sfgao))
    assert hr == 0 and pidl.value
    try:
        pidl_size = shell32.ILGetSize(pidl)
        child_bytes = ctypes.string_at(pidl.value, pidl_size)
    finally:
        ole32.CoTaskMemFree(pidl)

    # CIDA with empty desktop parent PIDL (2 zero bytes) + absolute child PIDL
    parent_bytes = b"\x00\x00"
    off_parent = 12  # 4 (cidl) + 4 (aoffset[0]) + 4 (aoffset[1])
    off_child = off_parent + len(parent_bytes)
    cida_bytes = struct.pack("<III", 1, off_parent, off_child) + parent_bytes + child_bytes

    mime_cida = QMimeData()
    mime_cida.setData(SHELL_IDLIST_MIME, QByteArray(cida_bytes))
    assert not mime_cida.hasUrls()

    win = MainWindow()
    enter_ev = QDragEnterEvent(
        QPoint(10, 10),
        Qt.DropAction.CopyAction,
        mime_cida,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    win.target_pool_table.dragEnterEvent(enter_ev)
    assert enter_ev.isAccepted()

    drop_ev = QDropEvent(
        QPointF(10.0, 10.0),
        Qt.DropAction.CopyAction,
        mime_cida,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    win.target_pool_table.dropEvent(drop_ev)
    assert drop_ev.isAccepted()
    assert win.target_files == [sample_pdf]

    app.processEvents()
    win.close()


def test_gui_window_and_splitter_shrink_freely(monkeypatch, tmp_path: Path) -> None:
    """Verify the window can shrink to compact sizes and the main splitter has generous range."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PDF_CLONER_HOME", str(tmp_path / "home"))

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    assert win.minimumSizeHint().width() <= 800

    win.resize(900, 620)
    win.show()
    app.processEvents()
    assert win.width() == 900

    # Drag main splitter far left and far right — both directions must move freely
    win.main_hsplitter.setSizes([280, 620])
    app.processEvents()
    left_narrow = win.main_hsplitter.sizes()[0]

    win.main_hsplitter.setSizes([580, 320])
    app.processEvents()
    left_wide = win.main_hsplitter.sizes()[0]

    assert left_wide - left_narrow >= 250
    win.close()


def test_gui_overwrite_target_with_and_without_backup(
    monkeypatch, sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    import pikepdf

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PDF_CLONER_HOME", str(tmp_path / "home"))

    app = QApplication.instance() or QApplication([])
    src, tgt_orig = sample_book_pair

    tgt_nobak = tmp_path / "DirectNoBak.pdf"
    tgt_nobak.write_bytes(tgt_orig.read_bytes())
    tgt_bak = tmp_path / "DirectWithBak.pdf"
    tgt_bak.write_bytes(tgt_orig.read_bytes())

    win = MainWindow()
    win.load_source(src)
    win.load_target(tgt_nobak)

    for _ in range(100):
        app.processEvents()
        if win.source_info is not None and win.target_info is not None:
            break
        time.sleep(0.02)

    # Default state: overwrite off, backup checkbox disabled
    assert win.chk_in_place.isChecked() is False
    assert win.chk_backup.isChecked() is True
    assert win.chk_backup.isEnabled() is False
    assert win.out_edit.isEnabled() is True
    assert win.btn_out.isEnabled() is True

    # Enable overwrite + disable .bak backup
    win.chk_in_place.setChecked(True)
    assert win.chk_backup.isEnabled() is True
    assert win.out_edit.isEnabled() is False
    assert win.btn_out.isEnabled() is False
    assert "DirectNoBak.pdf" in win.out_edit.placeholderText()
    assert win.queue_table.item(0, 5).text() == "<overwrite target (.bak)>"

    win.chk_backup.setChecked(False)
    assert "no backup file" in win.out_edit.placeholderText()
    assert win.queue_table.item(0, 5).text() == "<overwrite target>"
    assert "Overwrite target (no backup)" in win.settings_section.summary_label.text()

    win._run_transfer(dry_run=False)
    for _ in range(200):
        app.processEvents()
        if win._active_batch_worker is None:
            break
        time.sleep(0.02)

    assert win.jobs[0].status == BatchJobStatus.DONE
    assert not Path(f"{tgt_nobak}.bak").exists()
    assert not (tmp_path / "DirectNoBak_cloned.pdf").exists()
    with pikepdf.open(tgt_nobak) as pdf:
        with pdf.open_outline() as outline:
            assert len(outline.root) == 2

    # Second run with .bak backup enabled
    win.chk_backup.setChecked(True)
    win.load_target(tgt_bak)
    for _ in range(100):
        app.processEvents()
        if win.target_info is not None:
            break
        time.sleep(0.02)

    win._run_transfer(dry_run=False)
    for _ in range(200):
        app.processEvents()
        if win._active_batch_worker is None:
            break
        time.sleep(0.02)

    assert win.jobs[0].status == BatchJobStatus.DONE
    assert Path(f"{tgt_bak}.bak").is_file()
    assert not (tmp_path / "DirectWithBak_cloned.pdf").exists()

    # Settings persistence check
    win.chk_backup.setChecked(False)
    win.close()

    win2 = MainWindow()
    assert win2.chk_in_place.isChecked() is True
    assert win2.chk_backup.isChecked() is False
    assert win2.chk_backup.isEnabled() is True
    app.processEvents()
    win2.close()


def test_gui_run_selected_multi_row_and_stale_status_reset(
    monkeypatch, sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    import pikepdf

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PDF_CLONER_HOME", str(tmp_path / "home"))

    app = QApplication.instance() or QApplication([])
    src, tgt_orig = sample_book_pair
    orig_bytes = tgt_orig.read_bytes()

    tgt1 = tmp_path / "Target1.pdf"
    tgt2 = tmp_path / "Target2.pdf"
    tgt3 = tmp_path / "Target3.pdf"
    for p in (tgt1, tgt2, tgt3):
        p.write_bytes(orig_bytes)

    win = MainWindow()
    win.chk_in_place.setChecked(True)
    win.chk_backup.setChecked(False)
    win.add_jobs(
        [
            BatchJob(source_path=src, target_path=tgt1),
            BatchJob(source_path=src, target_path=tgt2),
            BatchJob(source_path=src, target_path=tgt3),
        ]
    )

    for _ in range(100):
        app.processEvents()
        if win.source_info is not None and win.target_info is not None:
            break
        time.sleep(0.02)

    assert win.act_transfer.text() == "Run Batch (3)"
    assert win.act_run_selected.text() == "Run Selected (1)"

    # Uncheck row 2 and highlight rows 0 and 2: Run Selected must ignore Run checkboxes
    win.jobs[2].enabled = False
    win._refresh_queue_table()
    win.queue_table.clearSelection()
    for r in (0, 2):
        win.queue_table.selectionModel().select(
            win.queue_table.model().index(r, 0),
            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
        )
    app.processEvents()

    assert win.act_run_selected.text() == "Run Selected (2)"
    assert win.act_transfer.text() == "Run Batch (2)"

    win.act_run_selected.trigger()
    for _ in range(200):
        app.processEvents()
        if win._active_batch_worker is None:
            break
        time.sleep(0.02)

    assert win._active_batch_worker is None
    assert win.jobs[0].status == BatchJobStatus.DONE
    assert win.jobs[1].status == BatchJobStatus.PENDING
    assert win.jobs[2].status == BatchJobStatus.DONE

    with pikepdf.open(tgt1) as pdf1:
        with pdf1.open_outline() as outline1:
            assert len(outline1.root) == 2
    with pikepdf.open(tgt3) as pdf3:
        with pdf3.open_outline() as outline3:
            assert len(outline3.root) == 2
    assert tgt2.read_bytes() == orig_bytes

    # Changing a transfer setting resets stale Done statuses back to Pending
    win.cat_policies[TransferCategory.LINKS].setCurrentText("replace")
    assert win.jobs[0].status == BatchJobStatus.PENDING
    assert win.jobs[1].status == BatchJobStatus.PENDING
    assert win.jobs[2].status == BatchJobStatus.PENDING

    # Re-run row 0, then toggle overwrite target off and verify reset to Pending
    win.queue_table.clearSelection()
    win.queue_table.selectRow(0)
    app.processEvents()
    assert win.act_run_selected.text() == "Run Selected (1)"
    win.act_run_selected.trigger()
    for _ in range(200):
        app.processEvents()
        if win._active_batch_worker is None:
            break
        time.sleep(0.02)

    assert win.jobs[0].status == BatchJobStatus.DONE
    win.chk_in_place.setChecked(False)
    assert win.jobs[0].status == BatchJobStatus.PENDING

    app.processEvents()
    win.close()


def test_gui_selected_row_highlight_visibility(
    monkeypatch, sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PDF_CLONER_HOME", str(tmp_path / "home"))

    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    src, tgt = sample_book_pair

    win = MainWindow()
    assert "#1f6feb" in win.styleSheet()
    assert "#1c56a8" in win.styleSheet()

    win.add_jobs([BatchJob(source_path=src, target_path=tgt)])
    win.jobs[0].status = BatchJobStatus.DONE
    win._refresh_queue_table()
    win.queue_table.selectRow(0)
    win.show()
    app.processEvents()

    # Verify the selected status cell ("Done", custom green foreground) renders with blue bg & crisp white text
    status_idx = win.queue_table.model().index(0, 6)
    win.queue_table.scrollTo(status_idx)
    app.processEvents()
    status_rect = win.queue_table.visualRect(status_idx)
    img = win.queue_table.viewport().grab().toImage()
    colors = {
        (c.red(), c.green(), c.blue())
        for x in range(status_rect.left() + 1, status_rect.right())
        for y in range(status_rect.top() + 1, status_rect.bottom())
        for c in (img.pixelColor(x, y),)
    }
    assert any(b > r + 40 and b > 100 for r, g, b in colors)
    assert any(r > 230 and g > 230 and b > 230 for r, g, b in colors)
    assert not any(g > r + 40 and g < 160 and b < 90 for r, g, b in colors)

    win.close()


def test_gui_queue_ctrl_and_shift_single_click_selection(
    monkeypatch, sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    from PySide6.QtTest import QTest

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PDF_CLONER_HOME", str(tmp_path / "home"))

    app = QApplication.instance() or QApplication([])
    src, tgt = sample_book_pair

    srcs: list[Path] = []
    tgts: list[Path] = []
    for i in range(4):
        sp = tmp_path / f"Src{i}.pdf"
        tp = tmp_path / f"Tgt{i}.pdf"
        sp.write_bytes(src.read_bytes())
        tp.write_bytes(tgt.read_bytes())
        srcs.append(sp)
        tgts.append(tp)

    win = MainWindow()
    win.add_jobs([BatchJob(source_path=s, target_path=t) for s, t in zip(srcs, tgts)])
    win.show()
    app.processEvents()

    def click_cell(table, row: int, col: int, modifier=Qt.KeyboardModifier.NoModifier) -> None:
        idx = table.model().index(row, col)
        table.scrollTo(idx)
        app.processEvents()
        pos = table.visualRect(idx).center()
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, modifier, pos)
        app.processEvents()

    # Single click row 0
    click_cell(win.queue_table, 0, 1)
    assert win.queue_table.selected_row_indices() == [0]
    assert win.act_run_selected.text() == "Run Selected (1)"

    # Single Ctrl+click row 2 must add row 2 without needing double-click
    click_cell(win.queue_table, 2, 1, Qt.KeyboardModifier.ControlModifier)
    assert win.queue_table.selected_row_indices() == [0, 2]
    assert win.act_run_selected.text() == "Run Selected (2)"

    # Single Ctrl+click row 0 must deselect row 0 and keep row 2 selected
    click_cell(win.queue_table, 0, 1, Qt.KeyboardModifier.ControlModifier)
    assert win.queue_table.selected_row_indices() == [2]
    assert win.act_run_selected.text() == "Run Selected (1)"

    # Single click row 0, then Shift+click row 3 must select rows 0..3
    click_cell(win.queue_table, 0, 1)
    click_cell(win.queue_table, 3, 1, Qt.KeyboardModifier.ShiftModifier)
    assert win.queue_table.selected_row_indices() == [0, 1, 2, 3]
    assert win.act_run_selected.text() == "Run Selected (4)"

    # Verify Ctrl+single-click also works in Unpaired Sources pool table
    unpaired_extra: list[Path] = []
    for i in range(3):
        up = tmp_path / f"Unpaired{i}.pdf"
        up.write_bytes(src.read_bytes())
        unpaired_extra.append(up)
    win.add_source_files(unpaired_extra)
    app.processEvents()
    click_cell(win.source_pool_table, 0, 0)
    click_cell(win.source_pool_table, 2, 0, Qt.KeyboardModifier.ControlModifier)
    assert win.source_pool_table.selected_row_indices() == [0, 2]

    win.close()


def test_gui_add_folder_pairs_loads_all_pdfs_including_unpaired(
    monkeypatch, sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    from pdf_cloner.gui.dialogs import FolderPairDialog

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PDF_CLONER_HOME", str(tmp_path / "home"))

    app = QApplication.instance() or QApplication([])
    src_sample, tgt_sample = sample_book_pair

    src_dir = tmp_path / "src_folder"
    tgt_dir = tmp_path / "tgt_folder"
    src_dir.mkdir()
    tgt_dir.mkdir()

    s_exact = src_dir / "Exact Book.pdf"
    s_norm = src_dir / "Normalized Book (Finished).pdf"
    s_fuzzy = src_dir / "The Card Games Bible.pdf"
    s_unpaired = src_dir / "Unmatched Source Book.pdf"
    (src_dir / "notes.txt").write_text("ignore me", encoding="utf-8")

    t_exact = tgt_dir / "Exact Book.pdf"
    t_norm = tgt_dir / "Normalized Book.pdf"
    t_fuzzy = tgt_dir / "The Card Games Bible - Over 150 Games and Tricks.pdf"
    t_unpaired = tgt_dir / "Completely Different Target.pdf"

    for p in (s_exact, s_norm, s_fuzzy, s_unpaired):
        p.write_bytes(src_sample.read_bytes())
    for p in (t_exact, t_norm, t_fuzzy, t_unpaired):
        p.write_bytes(tgt_sample.read_bytes())

    # Verify dialog preview reports all files, matched pairs, and unpaired counts
    preview_dlg = FolderPairDialog(source_dir=str(src_dir), target_dir=str(tgt_dir))
    assert "4 source file(s)" in preview_dlg.preview_label.text()
    assert "4 target PDF(s)" in preview_dlg.preview_label.text()
    assert "3 auto-matched pair(s)" in preview_dlg.preview_label.text()
    assert "1 unpaired source, 1 unpaired target" in preview_dlg.preview_label.text()
    preview_dlg.close()

    # Accept dialog through MainWindow._add_folders_dialog
    monkeypatch.setattr(
        FolderPairDialog, "exec", lambda self: FolderPairDialog.DialogCode.Accepted
    )

    win = MainWindow()
    win._add_folders_dialog(source_dir=str(src_dir), target_dir=str(tgt_dir))

    # All 4 source PDFs and all 4 target PDFs must be loaded (not just the exact matches!)
    assert set(win.source_files) == {s_exact, s_norm, s_fuzzy, s_unpaired}
    assert set(win.target_files) == {t_exact, t_norm, t_fuzzy, t_unpaired}
    assert len(win.jobs) == 3
    # Unpaired files land cleanly in Unpaired Sources and Unpaired Targets (no blank spacers)
    assert win.unpaired_sources == [s_unpaired]
    assert win.unpaired_targets == [t_unpaired]

    # Re-adding the same folder pair must deduplicate instead of adding duplicates
    win._add_folders_dialog(source_dir=str(src_dir), target_dir=str(tgt_dir))
    assert len(win.source_files) == 4
    assert len(win.target_files) == 4
    assert len(win.jobs) == 3

    # Folder pair with 0 auto-matches must still load all PDFs from both folders
    src_zero = tmp_path / "src_zero"
    tgt_zero = tmp_path / "tgt_zero"
    src_zero.mkdir()
    tgt_zero.mkdir()
    sz = src_zero / "Astronomy Atlas.pdf"
    tz = tgt_zero / "Botany Field Guide.pdf"
    sz.write_bytes(src_sample.read_bytes())
    tz.write_bytes(tgt_sample.read_bytes())

    win._add_folders_dialog(source_dir=str(src_zero), target_dir=str(tgt_zero))
    assert sz in win.source_files
    assert tz in win.target_files
    assert len(win.source_files) == 5
    assert len(win.target_files) == 5
    assert len(win.jobs) == 3

    app.processEvents()
    win.close()
