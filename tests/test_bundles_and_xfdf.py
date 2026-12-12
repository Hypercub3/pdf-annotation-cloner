"""Tests for .pdfclone.zip, .pdfclone.json, and .xfdf export/import round-trips."""

from __future__ import annotations

import zipfile
from pathlib import Path

from pdf_cloner.engine import TransferEngine
from pdf_cloner.matcher import build_offset_mapping
from pdf_cloner.models import TransferCategory, TransferOptions


def test_pdfclone_zip_roundtrip(sample_book_pair: tuple[Path, Path], tmp_path: Path) -> None:
    src, tgt = sample_book_pair
    bundle_zip = tmp_path / "book.pdfclone.zip"
    out = tmp_path / "from_zip.pdf"
    engine = TransferEngine()

    engine.export_bundle(src, bundle_zip)
    assert bundle_zip.is_file()
    with zipfile.ZipFile(bundle_zip, "r") as zf:
        names = set(zf.namelist())
        assert {"manifest.json", "outline.json", "page_labels.json", "links.json", "annotations.json", "donor.pdf"}.issubset(names)

    mapping = build_offset_mapping(6, 7, offset=1)
    rep = engine.import_bundle(bundle_zip, tgt, out, mapping=mapping)
    assert rep.stat_for(TransferCategory.OUTLINE).added == 3
    assert rep.stat_for(TransferCategory.LINKS).added == 2
    assert rep.stat_for(TransferCategory.ANNOTATIONS).added == 4

    info = engine.inspect_pdf(out)
    assert info.outline_count == 3
    assert info.link_count == 2
    assert info.annotation_count == 4


def test_pdfclone_json_and_xfdf_roundtrip(
    sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    src, tgt = sample_book_pair
    engine = TransferEngine()

    # .pdfclone.json
    bundle_json = tmp_path / "book.pdfclone.json"
    engine.export_bundle(src, bundle_json)
    out_json = tmp_path / "from_json.pdf"
    mapping = build_offset_mapping(6, 7, offset=1)
    engine.import_bundle(bundle_json, tgt, out_json, mapping=mapping)
    info_json = engine.inspect_pdf(out_json)
    assert info_json.outline_count == 3
    assert info_json.link_count == 2
    assert info_json.annotation_count == 4

    # .xfdf
    xfdf_path = tmp_path / "comments.xfdf"
    engine.export_bundle(src, xfdf_path)
    out_xfdf = tmp_path / "from_xfdf.pdf"
    engine.import_bundle(
        xfdf_path,
        tgt,
        out_xfdf,
        mapping=mapping,
        options=TransferOptions(categories={TransferCategory.ANNOTATIONS}),
    )
    info_xfdf = engine.inspect_pdf(out_xfdf)
    assert info_xfdf.annotation_count == 4
