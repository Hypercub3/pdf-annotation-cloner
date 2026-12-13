"""Offscreen PySide6 GUI smoke tests."""

from __future__ import annotations

import os
import time
from pathlib import Path

from PySide6.QtWidgets import QApplication

from pdf_cloner.engine import load_manifest, save_manifest
from pdf_cloner.gui.main_window import MainWindow
from pdf_cloner.gui.resources import load_app_icon
from pdf_cloner.matcher import build_offset_mapping
from pdf_cloner.models import BatchJob, BatchJobStatus, BatchMappingMode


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
