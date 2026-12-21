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
    scan_folder_pair,
)
from pdf_cloner.models import (
    BatchJob,
    BatchJobStatus,
    BatchMappingMode,
    PairMatchKind,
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


def test_scan_folder_pair_returns_all_pdfs_multi_tier_and_unpaired(
    sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    src, tgt = sample_book_pair
    src_dir = tmp_path / "src"
    tgt_dir = tmp_path / "tgt"
    out_dir = tmp_path / "out"
    (src_dir / "SubA").mkdir(parents=True)
    (src_dir / "SubB").mkdir(parents=True)
    (tgt_dir / "SubA").mkdir(parents=True)
    (tgt_dir / "SubB").mkdir(parents=True)

    # Top-level exact, normalized, fuzzy, unpaired, bundle, and unsupported
    s_exact = src_dir / "Exact Title.pdf"
    s_norm = src_dir / "Normalized Title (Finished).pdf"
    s_fuzzy = src_dir / "The Card Games Bible.pdf"
    s_unpaired = src_dir / "Only In Source.pdf"
    s_bundle = src_dir / "Only Bundle.pdfclone.zip"
    (src_dir / "ignore.epub").write_bytes(b"epub")

    t_exact = tgt_dir / "exact title.pdf"
    t_norm = tgt_dir / "Normalized Title.pdf"
    t_fuzzy = tgt_dir / "The Card Games Bible - Over 150 Games and Tricks.pdf"
    t_unpaired = tgt_dir / "Only In Target.pdf"

    for p in (s_exact, s_norm, s_fuzzy, s_unpaired):
        p.write_bytes(src.read_bytes())
    TransferEngine().export_bundle(src, s_bundle)
    for p in (t_exact, t_norm, t_fuzzy, t_unpaired):
        p.write_bytes(tgt.read_bytes())

    # Nested same-filename files in two subfolders to verify exact relative-path precedence
    s_sub_a = src_dir / "SubA" / "Shared.pdf"
    s_sub_b = src_dir / "SubB" / "Shared.pdf"
    t_sub_a = tgt_dir / "SubA" / "Shared.pdf"
    t_sub_b = tgt_dir / "SubB" / "Shared.pdf"
    for p in (s_sub_a, s_sub_b):
        p.write_bytes(src.read_bytes())
    for p in (t_sub_a, t_sub_b):
        p.write_bytes(tgt.read_bytes())

    # Non-recursive with bundles disabled
    scan_flat = scan_folder_pair(
        src_dir,
        tgt_dir,
        out_dir,
        recursive=False,
        include_bundles=False,
        mapping_mode=BatchMappingMode.OFFSET,
        offset=2,
    )
    assert set(scan_flat.source_files) == {s_exact, s_norm, s_fuzzy, s_unpaired}
    assert set(scan_flat.target_files) == {t_exact, t_norm, t_fuzzy, t_unpaired}
    assert len(scan_flat.paired_jobs) == 3
    by_src = {j.source_path: j for j in scan_flat.paired_jobs}
    assert by_src[s_exact].target_path == t_exact
    assert by_src[s_exact].pair_match_kind == PairMatchKind.EXACT
    assert by_src[s_norm].target_path == t_norm
    assert by_src[s_norm].pair_match_kind == PairMatchKind.NORMALIZED
    assert by_src[s_fuzzy].target_path == t_fuzzy
    assert by_src[s_fuzzy].pair_match_kind == PairMatchKind.FUZZY
    assert by_src[s_fuzzy].output_path == out_dir / f"{t_fuzzy.stem}_cloned.pdf"
    assert by_src[s_fuzzy].mapping_mode == BatchMappingMode.OFFSET
    assert by_src[s_fuzzy].offset == 2
    assert scan_flat.unpaired_sources == [s_unpaired]
    assert scan_flat.unpaired_targets == [t_unpaired]

    # Recursive with bundles enabled preserves subfolder pairing and includes bundle in unpaired_sources
    scan_rec = scan_folder_pair(src_dir, tgt_dir, out_dir, recursive=True, include_bundles=True)
    rec_by_src = {j.source_path: j for j in scan_rec.paired_jobs}
    assert rec_by_src[s_sub_a].target_path == t_sub_a
    assert rec_by_src[s_sub_b].target_path == t_sub_b
    assert set(scan_rec.unpaired_sources) == {s_unpaired, s_bundle}
    assert scan_rec.unpaired_targets == [t_unpaired]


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
