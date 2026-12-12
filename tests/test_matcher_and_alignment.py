"""Tests for automatic page matching and content-aware visual alignment."""

from __future__ import annotations

from pathlib import Path

from pdf_cloner.engine import TransferEngine
from pdf_cloner.geometry import PageCoordTransformer
from pdf_cloner.matcher import estimate_content_transform
from pdf_cloner.models import AlignmentMode, Rect
from pdf_cloner.pdf_io import open_fitz, open_pikepdf
from tests.conftest import make_text_book_pdf


def test_auto_match_with_cover_and_inserted_middle_page(tmp_path: Path) -> None:
    src_pages = [
        {"title": f"Chapter {i}", "body": f"Unique chapter {i} text with marker {i * 97}."}
        for i in range(1, 6)
    ]
    tgt_pages = (
        [{"title": "Front Cover", "body": "Cover"}]
        + src_pages[:2]
        + [{"title": "Inserted Plate", "body": "Illustration plate"}]
        + src_pages[2:]
    )
    src = make_text_book_pdf(tmp_path / "src.pdf", src_pages)
    tgt = make_text_book_pdf(tmp_path / "tgt.pdf", tgt_pages)

    mapping = TransferEngine().auto_match(src, tgt)
    assert mapping.map_page(0) == 1
    assert mapping.map_page(1) == 2
    assert mapping.map_page(2) == 4
    assert mapping.map_page(3) == 5
    assert mapping.map_page(4) == 6


def test_content_aware_alignment_recovers_margin_shift(tmp_path: Path) -> None:
    pages = [{"title": "Aligned Page", "body": "Testing content-aware alignment transform."}]
    src = make_text_book_pdf(tmp_path / "src_shift.pdf", pages, margin_shift=(0.0, 0.0))
    tgt = make_text_book_pdf(tmp_path / "tgt_shift.pdf", pages, margin_shift=(40.0, 30.0))

    sdoc = open_fitz(src)
    tdoc = open_fitz(tgt)
    try:
        vt = estimate_content_transform(sdoc, tdoc, 0, 0)
    finally:
        sdoc.close()
        tdoc.close()

    with open_pikepdf(src) as sp, open_pikepdf(tgt) as tp:
        from pdf_cloner.extractors import extract_page_geometries

        sg = extract_page_geometries(sp)[0]
        tg = extract_page_geometries(tp)[0]

    t = PageCoordTransformer(sg, tg, mode=AlignmentMode.CONTENT_AWARE, visual_transform=vt)
    # Point at (90, 682) in src (top-left text area) should shift by roughly (+40, -30) in PDF coords
    tx, ty = t.transform_point(90.0, 682.0)
    assert abs(tx - 130.0) < 12.0
    assert abs(ty - 652.0) < 12.0
