"""Synthetic PDF fixtures for testing PDF Annotation Cloner."""

from __future__ import annotations

from pathlib import Path

import fitz
import pikepdf
import pytest


def make_text_book_pdf(
    path: Path,
    page_specs: list[dict],
    *,
    page_size: tuple[float, float] = (612.0, 792.0),
    margin_shift: tuple[float, float] = (0.0, 0.0),
    scale: float = 1.0,
) -> Path:
    """Create a synthetic book PDF using PyMuPDF with distinct text/shapes per page."""
    doc = fitz.open()
    w, h = page_size
    dx, dy = margin_shift
    for idx, spec in enumerate(page_specs):
        page = doc.new_page(width=w, height=h)
        title = spec.get("title", f"Page {idx + 1}")
        body = spec.get("body", f"Unique content block for {title} number {idx * 17 + 3}.")
        box_rect = fitz.Rect(
            (72 + dx) * scale,
            (72 + dy) * scale,
            (w - 72 + dx) * scale,
            (h - 72 + dy) * scale,
        )
        page.draw_rect(box_rect, color=(0.2, 0.2, 0.2), width=1.2)
        page.insert_text(
            fitz.Point((90 + dx) * scale, (110 + dy) * scale),
            title,
            fontsize=18 * scale,
        )
        page.insert_text(
            fitz.Point((90 + dx) * scale, (150 + dy) * scale),
            body,
            fontsize=11 * scale,
        )
        # Draw a unique visual marker per page so visual matching works even without text
        bar_w = 40 + (idx % 7) * 35
        bar_y = 220 + (idx % 5) * 40
        page.draw_rect(
            fitz.Rect(
                (90 + dx) * scale,
                (bar_y + dy) * scale,
                (90 + bar_w + dx) * scale,
                (bar_y + 24 + dy) * scale,
            ),
            color=(0.1, 0.3, 0.7),
            fill=(0.1, 0.3, 0.7),
        )
    doc.save(str(path))
    doc.close()
    return path


def add_rich_customizations(pdf_path: Path, out_path: Path | None = None) -> Path:
    """Add outline, page labels, links, highlights, sticky notes, reply threads, ink, and metadata."""
    target = out_path or pdf_path
    with pikepdf.open(pdf_path, allow_overwriting_input=True) as pdf:
        # PageLabels: 0-1 -> roman i, ii; 2+ -> decimal 1..
        pdf.Root["/PageLabels"] = pikepdf.Dictionary(
            Nums=pikepdf.Array(
                [
                    0,
                    pikepdf.Dictionary(S=pikepdf.Name("/r"), St=1),
                    2,
                    pikepdf.Dictionary(S=pikepdf.Name("/D"), St=1),
                ]
            )
        )

        # Outline with nested child + XYZ + URI + color/flags
        outlines = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name("/Outlines")))
        ch1 = pdf.make_indirect(
            pikepdf.Dictionary(
                Title=pikepdf.String("Chapter 1"),
                Parent=outlines,
                Dest=pikepdf.Array([pdf.pages[2].obj, pikepdf.Name("/XYZ"), 72.0, 700.0, 1.0]),
                C=pikepdf.Array([0.1, 0.2, 0.8]),
                F=2,
            )
        )
        sec1 = pdf.make_indirect(
            pikepdf.Dictionary(
                Title=pikepdf.String("Section 1.1"),
                Parent=ch1,
                Dest=pikepdf.Array([pdf.pages[3].obj, pikepdf.Name("/Fit")]),
            )
        )
        ch1["/First"] = sec1
        ch1["/Last"] = sec1
        ch1["/Count"] = 1

        ext = pdf.make_indirect(
            pikepdf.Dictionary(
                Title=pikepdf.String("Publisher Site"),
                Parent=outlines,
                A=pikepdf.Dictionary(
                    S=pikepdf.Name("/URI"),
                    URI=pikepdf.String("https://example.org/book"),
                ),
            )
        )
        ch1["/Next"] = ext
        ext["/Prev"] = ch1
        outlines["/First"] = ch1
        outlines["/Last"] = ext
        outlines["/Count"] = 3
        pdf.Root["/Outlines"] = outlines

        # Named destination
        pdf.Root["/Names"] = pikepdf.Dictionary(
            Dests=pikepdf.Dictionary(
                Names=pikepdf.Array(
                    [
                        pikepdf.String("appendix"),
                        pikepdf.Array([pdf.pages[4].obj, pikepdf.Name("/Fit")]),
                    ]
                )
            )
        )

        # Links on page 2 (internal) and page 3 (external URI)
        p2 = pdf.pages[2].obj
        internal_link = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Annot"),
                Subtype=pikepdf.Name("/Link"),
                Rect=pikepdf.Array([80.0, 620.0, 220.0, 650.0]),
                Dest=pikepdf.Array([pdf.pages[4].obj, pikepdf.Name("/XYZ"), 72.0, 720.0, None]),
                P=p2,
            )
        )
        p2["/Annots"] = pikepdf.Array([internal_link])

        p3 = pdf.pages[3].obj
        uri_link = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Annot"),
                Subtype=pikepdf.Name("/Link"),
                Rect=pikepdf.Array([80.0, 580.0, 260.0, 605.0]),
                A=pikepdf.Dictionary(S=pikepdf.Name("/URI"), URI=pikepdf.String("https://example.com")),
                P=p3,
            )
        )

        # Markup annotations on page 3: Highlight + Sticky Note + Popup + Reply (/IRT) + Ink
        hl = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Annot"),
                Subtype=pikepdf.Name("/Highlight"),
                Rect=pikepdf.Array([90.0, 630.0, 300.0, 650.0]),
                QuadPoints=pikepdf.Array([90.0, 650.0, 300.0, 650.0, 90.0, 630.0, 300.0, 630.0]),
                C=pikepdf.Array([1.0, 1.0, 0.0]),
                Contents=pikepdf.String("Key theorem"),
                T=pikepdf.String("Alice"),
                NM=pikepdf.String("hl-1"),
                P=p3,
            )
        )
        note = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Annot"),
                Subtype=pikepdf.Name("/Text"),
                Rect=pikepdf.Array([400.0, 630.0, 424.0, 654.0]),
                Contents=pikepdf.String("Check proof"),
                T=pikepdf.String("Alice"),
                NM=pikepdf.String("note-1"),
                Name=pikepdf.Name("/Comment"),
                P=p3,
            )
        )
        popup = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Annot"),
                Subtype=pikepdf.Name("/Popup"),
                Rect=pikepdf.Array([430.0, 540.0, 560.0, 654.0]),
                Open=True,
                Parent=note,
                P=p3,
            )
        )
        note["/Popup"] = popup

        reply = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Annot"),
                Subtype=pikepdf.Name("/Text"),
                Rect=pikepdf.Array([400.0, 630.0, 424.0, 654.0]),
                Contents=pikepdf.String("Verified!"),
                T=pikepdf.String("Bob"),
                NM=pikepdf.String("reply-1"),
                IRT=note,
                P=p3,
            )
        )
        ink = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Annot"),
                Subtype=pikepdf.Name("/Ink"),
                Rect=pikepdf.Array([100.0, 400.0, 200.0, 460.0]),
                InkList=pikepdf.Array([pikepdf.Array([100.0, 400.0, 150.0, 430.0, 200.0, 460.0])]),
                C=pikepdf.Array([0.9, 0.1, 0.1]),
                NM=pikepdf.String("ink-1"),
                P=p3,
            )
        )
        p3["/Annots"] = pikepdf.Array([uri_link, hl, note, popup, reply, ink])

        pdf.docinfo["/Title"] = pikepdf.String("Synthetic Textbook")
        pdf.docinfo["/Author"] = pikepdf.String("Test Author")
        pdf.Root["/PageLayout"] = pikepdf.Name("/TwoPageRight")
        pdf.save(target)
    return target


@pytest.fixture()
def sample_book_pair(tmp_path: Path) -> tuple[Path, Path]:
    """Return (source_pdf_with_customizations, clean_target_pdf_with_offset)."""
    pages = [
        {"title": f"Section {i}", "body": f"Detailed narrative for section {i} with unique seed {i * 31}."}
        for i in range(1, 7)
    ]
    src_raw = make_text_book_pdf(tmp_path / "src_raw.pdf", pages)
    src = add_rich_customizations(src_raw, tmp_path / "source.pdf")

    # Target has 1 extra cover page at the front (so source page i -> target page i+1)
    tgt_pages = [{"title": "Cover Page", "body": "Publisher front cover"}] + pages
    tgt = make_text_book_pdf(
        tmp_path / "target.pdf",
        tgt_pages,
        page_size=(595.0, 842.0),  # A4 instead of Letter
    )
    return src, tgt
