"""Tests for outline and page label extraction, remapping, and unmapped policies."""

from __future__ import annotations

from pathlib import Path

from pdf_cloner.engine import TransferEngine
from pdf_cloner.extractors import expand_page_labels, extract_page_labels
from pdf_cloner.matcher import build_offset_mapping, parse_range_rules
from pdf_cloner.models import MergePolicy, TransferCategory, TransferOptions, UnmappedPolicy
from pdf_cloner.pdf_io import open_pikepdf


def test_outline_and_page_labels_transfer_with_offset(
    sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    src, tgt = sample_book_pair
    out = tmp_path / "out.pdf"
    engine = TransferEngine()

    mapping = build_offset_mapping(6, 7, offset=1)
    opts = TransferOptions(
        categories={TransferCategory.OUTLINE, TransferCategory.PAGE_LABELS, TransferCategory.METADATA}
    )
    report = engine.transfer(src, tgt, out, mapping=mapping, options=opts)
    assert report.output_path == out
    assert report.stat_for(TransferCategory.OUTLINE).added == 3

    info = engine.inspect_pdf(out)
    assert info.outline_count == 3
    assert info.outline[0].title == "Chapter 1"
    assert info.outline[0].dest is not None
    # Source page 2 (0-based) + offset 1 -> target page 3 (0-based)
    assert info.outline[0].dest.page_index == 3
    assert info.outline[0].children[0].dest is not None
    assert info.outline[0].children[0].dest.page_index == 4
    assert info.outline[1].dest is not None
    assert info.outline[1].dest.uri == "https://example.org/book"

    # Page labels: target page 0 was unmapped -> default "1", target pages 1..2 -> i, ii, target pages 3+ -> 1..
    with open_pikepdf(out) as pdf:
        rules = extract_page_labels(pdf)
        expanded = expand_page_labels(rules, len(pdf.pages))
    assert expanded[1:5] == ["i", "ii", "1", "2"]


def test_outline_unmapped_policies(sample_book_pair: tuple[Path, Path], tmp_path: Path) -> None:
    src, tgt = sample_book_pair
    engine = TransferEngine()

    # Map only pages 1-2 -> 2-3 (so source page 2 / index 2 and 3 / index 3 are unmapped!)
    mapping = parse_range_rules("1-2->2-3", 6, 7)

    # 1. PRESERVE_UNLINKED
    out_pres = tmp_path / "pres.pdf"
    rep_pres = engine.transfer(
        src,
        tgt,
        out_pres,
        mapping=mapping,
        options=TransferOptions(
            categories={TransferCategory.OUTLINE},
            unmapped_policy=UnmappedPolicy.PRESERVE_UNLINKED,
        ),
    )
    assert rep_pres.stat_for(TransferCategory.OUTLINE).skipped_unmapped == 2
    info_pres = engine.inspect_pdf(out_pres)
    assert info_pres.outline_count == 3
    assert info_pres.outline[0].dest is None

    # 2. SNAP_NEAREST
    out_snap = tmp_path / "snap.pdf"
    rep_snap = engine.transfer(
        src,
        tgt,
        out_snap,
        mapping=mapping,
        options=TransferOptions(
            categories={TransferCategory.OUTLINE},
            unmapped_policy=UnmappedPolicy.SNAP_NEAREST,
        ),
    )
    assert rep_snap.stat_for(TransferCategory.OUTLINE).snapped_unmapped == 2
    info_snap = engine.inspect_pdf(out_snap)
    assert info_snap.outline[0].dest is not None
    assert info_snap.outline[0].dest.page_index == 2  # snapped to nearest mapped target (index 2)

    # 3. DROP
    out_drop = tmp_path / "drop.pdf"
    engine.transfer(
        src,
        tgt,
        out_drop,
        mapping=mapping,
        options=TransferOptions(
            categories={TransferCategory.OUTLINE},
            unmapped_policy=UnmappedPolicy.DROP,
        ),
    )
    info_drop = engine.inspect_pdf(out_drop)
    assert info_drop.outline_count == 1  # only the URI item remains
