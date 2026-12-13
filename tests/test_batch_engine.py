"""Tests for batch discovery, manifest I/O, run_batch execution, and cancellation."""

from __future__ import annotations

import json
import threading
from pathlib import Path

from pdf_cloner.engine import (
    TransferEngine,
    discover_folder_pairs,
    load_manifest,
    save_manifest,
)
from pdf_cloner.models import (
    BatchJob,
    BatchJobStatus,
    BatchMappingMode,
    TransferOptions,
)


def test_discover_folder_pairs_recursive_case_insensitive_and_bundles(
    sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    src, tgt = sample_book_pair
    src_dir = tmp_path / "src"
    tgt_dir = tmp_path / "tgt"
    out_dir = tmp_path / "out"
    (src_dir / "Sub").mkdir(parents=True)
    (tgt_dir / "Sub").mkdir(parents=True)

    # Flat PDF pair with differing case
    (src_dir / "BookA.PDF").write_bytes(src.read_bytes())
    (tgt_dir / "booka.pdf").write_bytes(tgt.read_bytes())

    # Nested bundle pair
    bundle_path = src_dir / "Sub" / "BookB.pdfclone.zip"
    TransferEngine().export_bundle(src, bundle_path)
    (tgt_dir / "Sub" / "BookB.pdf").write_bytes(tgt.read_bytes())

    # Non-recursive finds only flat pair
    flat_jobs = discover_folder_pairs(src_dir, tgt_dir, out_dir, recursive=False)
    assert len(flat_jobs) == 1
    assert flat_jobs[0].target_path == tgt_dir / "booka.pdf"
    assert flat_jobs[0].output_path == out_dir / "booka_cloned.pdf"

    # Recursive finds both PDF and bundle
    rec_jobs = discover_folder_pairs(
        src_dir,
        tgt_dir,
        out_dir,
        recursive=True,
        mapping_mode=BatchMappingMode.OFFSET,
        offset=1,
    )
    assert len(rec_jobs) == 2
    assert rec_jobs[0].mapping_mode == BatchMappingMode.OFFSET
    assert rec_jobs[0].offset == 1
    assert rec_jobs[1].is_bundle is True
    assert rec_jobs[1].output_path == out_dir / "Sub" / "BookB_cloned.pdf"


def test_manifest_roundtrip_and_legacy_list(
    sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    src, tgt = sample_book_pair
    out = tmp_path / "out.pdf"
    jobs = [
        BatchJob(
            source_path=src,
            target_path=tgt,
            output_path=out,
            mapping_mode=BatchMappingMode.OFFSET,
            offset=1,
            source_password="secret",
        ),
        BatchJob(
            source_path=src,
            target_path=tgt,
            enabled=False,
            mapping_mode=BatchMappingMode.RANGES,
            ranges="1-5->2-6",
        ),
    ]
    manifest_path = tmp_path / "nested" / "manifest.json"
    save_manifest(jobs, manifest_path)

    # Passwords must never be serialized to manifest
    raw_text = manifest_path.read_text(encoding="utf-8")
    assert "secret" not in raw_text

    loaded = load_manifest(manifest_path)
    assert len(loaded) == 2
    assert loaded[0].mapping_mode == BatchMappingMode.OFFSET
    assert loaded[0].offset == 1
    assert loaded[0].output_path == out
    assert loaded[1].enabled is False
    assert loaded[1].ranges == "1-5->2-6"

    # Legacy list format
    legacy_path = tmp_path / "legacy.json"
    legacy_path.write_text(
        json.dumps([{"source": str(src), "target": str(tgt), "output": str(out)}]),
        encoding="utf-8",
    )
    legacy_loaded = load_manifest(legacy_path)
    assert len(legacy_loaded) == 1
    assert legacy_loaded[0].mapping_mode == BatchMappingMode.IDENTITY


def test_run_batch_mixed_failure_isolation_and_cancellation(
    sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    src, tgt = sample_book_pair
    engine = TransferEngine()

    bundle_path = tmp_path / "book.pdfclone.zip"
    engine.export_bundle(src, bundle_path)

    out1 = tmp_path / "out1.pdf"
    out2 = tmp_path / "out2.pdf"
    out3 = tmp_path / "out3.pdf"

    jobs = [
        BatchJob(
            source_path=src,
            target_path=tgt,
            output_path=out1,
            mapping_mode=BatchMappingMode.OFFSET,
            offset=1,
        ),
        BatchJob(
            source_path=tmp_path / "does_not_exist.pdf",
            target_path=tgt,
            output_path=out2,
        ),
        BatchJob(
            source_path=bundle_path,
            target_path=tgt,
            output_path=out3,
            mapping_mode=BatchMappingMode.OFFSET,
            offset=1,
        ),
    ]

    progress_msgs: list[str] = []
    results = engine.run_batch(
        jobs,
        options=TransferOptions(),
        progress_cb=lambda cur, tot, msg: progress_msgs.append(msg),
    )

    assert len(results) == 3
    assert results[0].ok and out1.is_file()
    assert jobs[0].status == BatchJobStatus.DONE
    assert not results[1].ok and jobs[1].status == BatchJobStatus.FAILED
    assert results[2].ok and out3.is_file()
    assert jobs[2].status == BatchJobStatus.DONE
    assert any("Batch complete" in m for m in progress_msgs)

    # Test cancellation
    cancel_ev = threading.Event()
    cancel_jobs = [
        BatchJob(source_path=src, target_path=tgt, output_path=tmp_path / "c1.pdf"),
        BatchJob(source_path=src, target_path=tgt, output_path=tmp_path / "c2.pdf"),
    ]

    def _cancel_after_first(_res) -> None:
        cancel_ev.set()

    c_results = engine.run_batch(
        cancel_jobs,
        options=TransferOptions(dry_run=True),
        item_cb=_cancel_after_first,
        cancel_event=cancel_ev,
    )
    assert c_results[0].ok
    assert cancel_jobs[0].status == BatchJobStatus.DRY_RUN_OK
    assert c_results[1].cancelled
    assert cancel_jobs[1].status == BatchJobStatus.CANCELLED
