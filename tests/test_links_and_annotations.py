"""Tests for links, annotations, reply threads, merge deduplication, and page-bloat guard."""

from __future__ import annotations

from pathlib import Path

import fitz

from pdf_cloner.engine import TransferEngine
from pdf_cloner.matcher import build_offset_mapping
from pdf_cloner.models import MergePolicy, TransferCategory, TransferOptions
from pdf_cloner.pdf_io import open_pikepdf
from tests.conftest import add_rich_customizations, make_text_book_pdf


def test_links_annotations_and_reply_threads(
    sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    src, tgt = sample_book_pair
    out = tmp_path / "cloned.pdf"
    engine = TransferEngine()

    mapping = build_offset_mapping(6, 7, offset=1)
    opts = TransferOptions(categories={TransferCategory.LINKS, TransferCategory.ANNOTATIONS})
    report = engine.transfer(src, tgt, out, mapping=mapping, options=opts)

    assert report.stat_for(TransferCategory.LINKS).added == 2
    assert report.stat_for(TransferCategory.ANNOTATIONS).added == 4

    info = engine.inspect_pdf(out)
    assert info.link_count == 2
    assert info.annotation_count == 4

    # Internal link on source page 2 -> target page 3, pointing to source page 4 -> target page 5
    internal = [lnk for lnk in info.links if lnk.dest and lnk.dest.dest_type == "goto"][0]
    assert internal.page_index == 3
    assert internal.dest is not None and internal.dest.page_index == 5

    # Reply thread /IRT preserved
    with open_pikepdf(out) as pdf:
        p4_annots = pdf.pages[4].obj["/Annots"]
        replies = [a for a in p4_annots if "/IRT" in a]
        assert len(replies) == 1
        assert str(replies[0]["/IRT"]["/NM"]) == "note-1"

    # Merge again -> all duplicates skipped!
    out2 = tmp_path / "cloned_again.pdf"
    mapping_ident = build_offset_mapping(6, 7, offset=1)
    rep2 = engine.transfer(src, out, out2, mapping=mapping_ident, options=opts)
    assert rep2.stat_for(TransferCategory.LINKS).skipped_duplicate == 2
    assert rep2.stat_for(TransferCategory.ANNOTATIONS).skipped_duplicate == 4


def test_copy_foreign_does_not_bloat_target_with_source_images(tmp_path: Path) -> None:
    """Ensure cloning annotations from an image-heavy source does NOT copy source page images."""
    pages = [{"title": f"P{i}", "body": f"Body {i}"} for i in range(1, 7)]
    src_raw = make_text_book_pdf(tmp_path / "heavy_src_raw.pdf", pages)

    # Embed a large uncompressed-ish image stream on source page 3
    doc = fitz.open(str(src_raw))
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 800, 800), 0)
    pix.clear_with(128)
    doc[3].insert_image(fitz.Rect(50, 50, 500, 500), pixmap=pix)
    heavy_src = tmp_path / "heavy_src.pdf"
    doc.save(str(heavy_src))
    doc.close()

    add_rich_customizations(heavy_src)
    tgt = make_text_book_pdf(tmp_path / "light_tgt.pdf", pages)
    tgt_size_before = tgt.stat().st_size

    out = tmp_path / "light_out.pdf"
    TransferEngine().transfer(heavy_src, tgt, out)

    # Output size should be close to light_tgt, NOT inflated by heavy_src's image
    assert out.stat().st_size < tgt_size_before + 25_000
    with open_pikepdf(out) as pdf:
        for page in pdf.pages:
            res = page.obj.get("/Resources", {})
            xobj = res.get("/XObject", {}) if isinstance(res, dict) else {}
            assert len(xobj) == 0
