"""Unit tests for multi-tier auto-pairing, filename normalization, and dropped file collection."""

from __future__ import annotations

from pathlib import Path

from pdf_cloner.engine import (
    auto_pair_files,
    auto_pair_pools,
    classify_file_pair,
    collect_dropped_files,
    compute_stem_similarity,
    extract_file_stem,
    normalize_book_stem,
    pair_pools_in_order,
)
from pdf_cloner.models import BatchJob, BatchMappingMode, PairMatchKind


def test_normalize_book_stem_strips_workflow_tags_preserves_volumes() -> None:
    assert (
        normalize_book_stem("Little Giant Encyclopedia of Card Games (Finished)")
        == "little giant encyclopedia of card games"
    )
    assert (
        normalize_book_stem("Hoyle's Rules of Games [OCR] (Final)_cloned")
        == "hoyles rules of games"
    )
    assert normalize_book_stem("Encyclopedia (Vol 1)") != normalize_book_stem(
        "Encyclopedia (Vol 2)"
    )
    assert extract_file_stem(Path("BookA.pdfclone.zip")) == "BookA"
    assert extract_file_stem(Path("BookB.pdfclone.json")) == "BookB"


def test_compute_stem_similarity_avoids_false_positives_on_shared_phrases() -> None:
    # Different real books sharing "Encyclopedia of Card Games" must NOT false-positive
    sim_different = compute_stem_similarity(
        "Little Giant Encyclopedia of Card Games (Finished)",
        "Scarne's Encyclopedia of Card Games (Finished)",
    )
    assert sim_different < 0.72

    # Same book where one has a subtitle or minor spelling difference SHOULD match
    sim_subtitle = compute_stem_similarity(
        "The Card Games Bible - Over 150 Games and Tricks (Finished)",
        "The Card Games Bible",
    )
    assert sim_subtitle >= 0.75

    sim_typo = compute_stem_similarity(
        "Hoyle's Rules of Games",
        "Hoyles Rules of Game",
    )
    assert sim_typo >= 0.75


def test_auto_pair_multi_tier_exact_normalized_fuzzy_and_pinned(tmp_path: Path) -> None:
    src_dir = tmp_path / "src"
    tgt_dir = tmp_path / "tgt"
    src_dir.mkdir()
    tgt_dir.mkdir()

    s_exact = src_dir / "Chess Openings.pdf"
    s_bundle_dup = src_dir / "Chess Openings.pdfclone.zip"
    s_norm = src_dir / "Little Giant Encyclopedia of Card Games (Finished).pdf"
    s_fuzzy = src_dir / "The Card Games Bible - Over 150 Games and Tricks (Finished).pdf"
    s_unmatched = src_dir / "Scarne's Encyclopedia of Card Games (Finished).pdf"
    s_manual = src_dir / "Custom Annotated Source.pdf"

    t_exact = tgt_dir / "chess openings.pdf"
    t_norm = tgt_dir / "Little Giant Encyclopedia of Card Games.pdf"
    t_fuzzy = tgt_dir / "The Card Games Bible.pdf"
    t_unmatched = tgt_dir / "Completely Different Book.pdf"
    t_manual = tgt_dir / "Target Edition X.pdf"

    for p in (
        s_exact,
        s_bundle_dup,
        s_norm,
        s_fuzzy,
        s_unmatched,
        s_manual,
        t_exact,
        t_norm,
        t_fuzzy,
        t_unmatched,
        t_manual,
    ):
        p.write_bytes(b"%PDF-1.4\n%%EOF\n")

    pinned_job = BatchJob(
        source_path=s_manual,
        target_path=t_manual,
        mapping_mode=BatchMappingMode.OFFSET,
        offset=3,
        pair_match_kind=PairMatchKind.MANUAL,
        pair_confidence=1.0,
        pair_pinned=True,
    )

    jobs = auto_pair_files(
        [s_bundle_dup, s_exact, s_norm, s_fuzzy, s_unmatched, s_manual],
        [t_exact, t_norm, t_fuzzy, t_unmatched, t_manual],
        existing_jobs=[pinned_job],
    )

    by_src = {j.source_path: j for j in jobs}
    assert len(jobs) == 4

    # Pinned manual pair is preserved with its custom offset
    assert by_src[s_manual].target_path == t_manual
    assert by_src[s_manual].pair_pinned is True
    assert by_src[s_manual].pair_match_kind == PairMatchKind.MANUAL
    assert by_src[s_manual].offset == 3

    # Exact stem prefers PDF over bundle on tie
    assert by_src[s_exact].target_path == t_exact
    assert by_src[s_exact].pair_match_kind == PairMatchKind.EXACT
    assert s_bundle_dup not in by_src

    # Normalized match strips (Finished)
    assert by_src[s_norm].target_path == t_norm
    assert by_src[s_norm].pair_match_kind == PairMatchKind.NORMALIZED

    # Fuzzy subtitle match
    assert by_src[s_fuzzy].target_path == t_fuzzy
    assert by_src[s_fuzzy].pair_match_kind == PairMatchKind.FUZZY
    assert 0.72 <= by_src[s_fuzzy].pair_confidence < 1.0

    # Unrelated books remain unpaired
    assert s_unmatched not in by_src


def test_collect_dropped_files_mixed_files_folders_dedup_and_recursion(tmp_path: Path) -> None:
    folder = tmp_path / "books"
    sub = folder / "nested"
    sub.mkdir(parents=True)

    f1 = tmp_path / "Loose.pdf"
    f2 = folder / "Top.pdf"
    f3 = folder / "Notes.txt"
    f4 = sub / "Deep.pdf"
    f5 = sub / "Bundle.pdfclone.zip"

    for p in (f1, f2, f3, f4, f5):
        p.write_bytes(b"data")

    # Source role, recursive=True, with f2 already present
    added, dups, unsup = collect_dropped_files(
        [f1, folder, f1],
        role="source",
        recursive=True,
        existing=[f2],
    )
    assert set(added) == {f1, f4, f5}
    assert dups == 2  # f2 already existing + second f1
    assert unsup == 1  # Notes.txt

    # Target role, recursive=False (ignores subfolder and ignores bundles)
    added_t, dups_t, unsup_t = collect_dropped_files(
        [folder],
        role="target",
        recursive=False,
    )
    assert added_t == [f2]
    assert dups_t == 0
    assert unsup_t == 1

    # Target role, recursive=True still rejects .pdfclone.zip
    added_t_rec, _, unsup_t_rec = collect_dropped_files(
        [folder],
        role="target",
        recursive=True,
    )
    assert set(added_t_rec) == {f2, f4}
    assert unsup_t_rec == 2  # Notes.txt + Bundle.pdfclone.zip


def test_auto_pair_pools_and_pair_in_order(tmp_path: Path) -> None:
    s1 = tmp_path / "Alpha (Finished).pdf"
    s2 = tmp_path / "Unmatched Source.pdf"
    s3 = tmp_path / "Extra Source.pdf"
    t1 = tmp_path / "Alpha.pdf"
    t2 = tmp_path / "Unmatched Target.pdf"
    for p in (s1, s2, s3, t1, t2):
        p.write_bytes(b"%PDF-1.4\n%%EOF\n")

    kind_norm, _ = classify_file_pair(s1, t1)
    assert kind_norm == PairMatchKind.NORMALIZED
    kind_man, _ = classify_file_pair(s2, t2)
    assert kind_man == PairMatchKind.MANUAL

    jobs, rem_src, rem_tgt = auto_pair_pools([s2, s1, s3], [t2, t1])
    assert len(jobs) == 1
    assert jobs[0].source_path == s1 and jobs[0].target_path == t1
    assert rem_src == [s2, s3]
    assert rem_tgt == [t2]

    ordered_jobs, rem_src2, rem_tgt2 = pair_pools_in_order(rem_src, rem_tgt)
    assert len(ordered_jobs) == 1
    assert ordered_jobs[0].source_path == s2 and ordered_jobs[0].target_path == t2
    assert ordered_jobs[0].pair_match_kind == PairMatchKind.MANUAL
    assert rem_src2 == [s3]
    assert rem_tgt2 == []
