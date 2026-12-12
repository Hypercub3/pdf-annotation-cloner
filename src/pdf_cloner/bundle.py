"""Portable export and import for .pdfclone.zip, .pdfclone.json, and .xfdf."""

from __future__ import annotations

import hashlib
import io
import json
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pikepdf

from pdf_cloner import __version__
from pdf_cloner.appliers import _safe_copy_annot
from pdf_cloner.extractors import (
    build_page_objgen_map,
    extract_annotations,
    extract_links,
    extract_metadata,
    extract_named_destinations,
    extract_outline,
    extract_page_geometries,
    extract_page_labels,
)
from pdf_cloner.models import (
    AnnotationRecord,
    LinkRecord,
    MetadataRecord,
    OutlineNode,
    PageGeometry,
    PageLabelRule,
    Rect,
    TransferCategory,
)


@dataclass
class ExtractedBundle:
    """In-memory representation of extracted PDF customizations."""

    source_filename: str
    source_sha256: str
    page_count: int
    page_geometries: list[PageGeometry]
    outline: list[OutlineNode]
    page_labels: list[PageLabelRule]
    links: list[LinkRecord]
    annotations: list[AnnotationRecord]
    metadata: MetadataRecord
    donor_pdf_bytes: bytes | None = None


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_all_from_pdf(
    pdf: pikepdf.Pdf,
    source_path: Path | str,
    categories: set[TransferCategory] | None = None,
    *,
    include_donor_pdf: bool = False,
) -> ExtractedBundle:
    """Extract all requested customization categories from an open ``pikepdf.Pdf``."""
    cats = categories if categories is not None else set(TransferCategory)
    p = Path(source_path)
    page_map = build_page_objgen_map(pdf)
    geoms = extract_page_geometries(pdf)
    named_dests = extract_named_destinations(pdf, page_map)

    outline = (
        extract_outline(pdf, page_map, named_dests)
        if TransferCategory.OUTLINE in cats
        else []
    )
    page_labels = (
        extract_page_labels(pdf)
        if TransferCategory.PAGE_LABELS in cats
        else []
    )
    links = (
        extract_links(pdf, page_map, named_dests)
        if TransferCategory.LINKS in cats
        else []
    )
    annotations = (
        extract_annotations(pdf)
        if TransferCategory.ANNOTATIONS in cats
        else []
    )
    metadata = (
        extract_metadata(pdf, page_map, named_dests)
        if TransferCategory.METADATA in cats
        else MetadataRecord()
    )

    donor_bytes: bytes | None = None
    if include_donor_pdf and (
        TransferCategory.LINKS in cats or TransferCategory.ANNOTATIONS in cats
    ):
        donor_bytes, links, annotations = _build_donor_pdf_bytes(
            pdf, geoms, links, annotations, cats
        )

    return ExtractedBundle(
        source_filename=p.name,
        source_sha256=_sha256_file(p) if p.is_file() else "",
        page_count=len(pdf.pages),
        page_geometries=geoms,
        outline=outline,
        page_labels=page_labels,
        links=links,
        annotations=annotations,
        metadata=metadata,
        donor_pdf_bytes=donor_bytes,
    )


def _build_donor_pdf_bytes(
    src_pdf: pikepdf.Pdf,
    geoms: list[PageGeometry],
    links: list[LinkRecord],
    annotations: list[AnnotationRecord],
    cats: set[TransferCategory],
) -> tuple[bytes, list[LinkRecord], list[AnnotationRecord]]:
    """Create a tiny blank-page ``donor.pdf`` carrying only stripped link/annotation objects.

    Updates ``source_objgen`` on ``links`` and ``annotations`` to match the objects in
    ``donor.pdf`` so lossless import works seamlessly.
    """
    donor = pikepdf.Pdf.new()
    for g in geoms:
        page_dict = pikepdf.Dictionary(
            Type=pikepdf.Name("/Page"),
            MediaBox=pikepdf.Array(g.media_box.as_list()),
            CropBox=pikepdf.Array(g.crop_box.as_list()),
            Rotate=int(g.rotation),
        )
        donor.pages.append(pikepdf.Page(page_dict))

    # Index original source objects
    orig_by_og: dict[tuple[int, int], pikepdf.Dictionary] = {}
    for page in src_pdf.pages:
        for annot in page.obj.get("/Annots", []):
            if isinstance(annot, pikepdf.Dictionary) and hasattr(annot, "objgen"):
                if annot.objgen != (0, 0):
                    orig_by_og[annot.objgen] = annot

    new_links: list[LinkRecord] = []
    if TransferCategory.LINKS in cats:
        for rec in links:
            src_obj = orig_by_og.get(rec.source_objgen) if rec.source_objgen else None
            if src_obj is not None:
                copied = _safe_copy_annot(donor, src_obj, drop_ap=False)
                page_obj = donor.pages[rec.page_index].obj
                copied["/P"] = page_obj
                if "/Annots" not in page_obj:
                    page_obj["/Annots"] = pikepdf.Array()
                page_obj["/Annots"].append(copied)
                rec = LinkRecord(
                    page_index=rec.page_index,
                    rect=rec.rect,
                    dest=rec.dest,
                    quad_points=rec.quad_points,
                    border=rec.border,
                    color=rec.color,
                    highlight_mode=rec.highlight_mode,
                    source_objgen=copied.objgen,
                )
            new_links.append(rec)
    else:
        new_links = links

    new_annots: list[AnnotationRecord] = []
    if TransferCategory.ANNOTATIONS in cats:
        og_remap: dict[tuple[int, int], tuple[int, int]] = {}
        for rec in annotations:
            src_obj = orig_by_og.get(rec.source_objgen) if rec.source_objgen else None
            new_og = None
            if src_obj is not None:
                copied = _safe_copy_annot(donor, src_obj, drop_ap=False)
                page_obj = donor.pages[rec.page_index].obj
                copied["/P"] = page_obj
                if "/Popup" in src_obj and isinstance(src_obj["/Popup"], pikepdf.Dictionary):
                    pop_copied = _safe_copy_annot(donor, src_obj["/Popup"], drop_ap=False)
                    pop_copied["/Parent"] = copied
                    pop_copied["/P"] = page_obj
                    copied["/Popup"] = pop_copied
                    if "/Annots" not in page_obj:
                        page_obj["/Annots"] = pikepdf.Array()
                    page_obj["/Annots"].append(pop_copied)
                if "/Annots" not in page_obj:
                    page_obj["/Annots"] = pikepdf.Array()
                page_obj["/Annots"].append(copied)
                new_og = copied.objgen
                if rec.source_objgen:
                    og_remap[rec.source_objgen] = new_og

            new_rec = AnnotationRecord(
                page_index=rec.page_index,
                subtype=rec.subtype,
                rect=rec.rect,
                contents=rec.contents,
                author=rec.author,
                subject=rec.subject,
                nm=rec.nm,
                created=rec.created,
                modified=rec.modified,
                color=rec.color,
                interior_color=rec.interior_color,
                opacity=rec.opacity,
                flags=rec.flags,
                quad_points=rec.quad_points,
                ink_list=rec.ink_list,
                vertices=rec.vertices,
                line_coords=rec.line_coords,
                callout_line=rec.callout_line,
                icon_name=rec.icon_name,
                irt_nm=rec.irt_nm,
                irt_objgen=rec.irt_objgen,
                popup_rect=rec.popup_rect,
                popup_open=rec.popup_open,
                rich_text=rec.rich_text,
                border_width=rec.border_width,
                source_objgen=new_og,
            )
            new_annots.append(new_rec)

        # Remap irt_objgen references to donor objgens
        for rec in new_annots:
            if rec.irt_objgen and rec.irt_objgen in og_remap:
                rec.irt_objgen = og_remap[rec.irt_objgen]
    else:
        new_annots = annotations

    buf = io.BytesIO()
    donor.save(buf)
    donor.close()
    return buf.getvalue(), new_links, new_annots


def _bundle_to_json_dict(bundle: ExtractedBundle) -> dict[str, Any]:
    return {
        "manifest": {
            "format_version": "1.0",
            "app_version": __version__,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_filename": bundle.source_filename,
            "source_sha256": bundle.source_sha256,
            "page_count": bundle.page_count,
            "has_donor_pdf": bundle.donor_pdf_bytes is not None,
        },
        "page_geometry": [g.to_dict() for g in bundle.page_geometries],
        "outline": [n.to_dict() for n in bundle.outline],
        "page_labels": [r.to_dict() for r in bundle.page_labels],
        "links": [lnk.to_dict() for lnk in bundle.links],
        "annotations": [a.to_dict() for a in bundle.annotations],
        "metadata": bundle.metadata.to_dict(),
    }


def _bundle_from_json_dict(
    data: dict[str, Any], donor_pdf_bytes: bytes | None = None
) -> ExtractedBundle:
    manifest = data.get("manifest", {})
    return ExtractedBundle(
        source_filename=str(manifest.get("source_filename", "")),
        source_sha256=str(manifest.get("source_sha256", "")),
        page_count=int(manifest.get("page_count", len(data.get("page_geometry", [])))),
        page_geometries=[
            PageGeometry.from_dict(g) for g in data.get("page_geometry", [])
        ],
        outline=[OutlineNode.from_dict(n) for n in data.get("outline", [])],
        page_labels=[PageLabelRule.from_dict(r) for r in data.get("page_labels", [])],
        links=[LinkRecord.from_dict(lnk) for lnk in data.get("links", [])],
        annotations=[AnnotationRecord.from_dict(a) for a in data.get("annotations", [])],
        metadata=MetadataRecord.from_dict(data.get("metadata", {})),
        donor_pdf_bytes=donor_pdf_bytes,
    )


def export_pdfclone_zip(bundle: ExtractedBundle, output_path: Path | str) -> Path:
    """Write a ``.pdfclone.zip`` lossless bundle."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = _bundle_to_json_dict(bundle)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for section in (
            "manifest",
            "page_geometry",
            "outline",
            "page_labels",
            "links",
            "annotations",
            "metadata",
        ):
            zf.writestr(f"{section}.json", json.dumps(payload[section], indent=2))
        if bundle.donor_pdf_bytes is not None:
            zf.writestr("donor.pdf", bundle.donor_pdf_bytes)
    return out


def export_pdfclone_json(bundle: ExtractedBundle, output_path: Path | str) -> Path:
    """Write a single human-readable ``.pdfclone.json`` bundle."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = _bundle_to_json_dict(bundle)
    payload["manifest"]["has_donor_pdf"] = False
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return out


def load_pdfclone_bundle(bundle_path: Path | str) -> ExtractedBundle:
    """Load either ``.pdfclone.zip`` or ``.pdfclone.json``."""
    p = Path(bundle_path)
    if p.suffix.lower() == ".zip" or p.name.lower().endswith(".pdfclone.zip"):
        with zipfile.ZipFile(p, "r") as zf:
            data: dict[str, Any] = {}
            for section in (
                "manifest",
                "page_geometry",
                "outline",
                "page_labels",
                "links",
                "annotations",
                "metadata",
            ):
                fname = f"{section}.json"
                if fname in zf.namelist():
                    data[section] = json.loads(zf.read(fname).decode("utf-8"))
            donor_bytes = zf.read("donor.pdf") if "donor.pdf" in zf.namelist() else None
        return _bundle_from_json_dict(data, donor_pdf_bytes=donor_bytes)

    raw = json.loads(p.read_text(encoding="utf-8"))
    return _bundle_from_json_dict(raw, donor_pdf_bytes=None)


# ---------------------------------------------------------------------------
# XFDF Export / Import (ISO 19444-1)
# ---------------------------------------------------------------------------

_XFDF_NS = "http://ns.adobe.com/xfdf/"

_SUBTYPE_TO_XFDF_TAG = {
    "Text": "text",
    "Highlight": "highlight",
    "Underline": "underline",
    "StrikeOut": "strikeout",
    "Squiggly": "squiggly",
    "FreeText": "freetext",
    "Ink": "ink",
    "Line": "line",
    "Square": "square",
    "Circle": "circle",
    "Polygon": "polygon",
    "PolyLine": "polyline",
    "Stamp": "stamp",
    "Caret": "caret",
}
_XFDF_TAG_TO_SUBTYPE = {v: k for k, v in _SUBTYPE_TO_XFDF_TAG.items()}


def _color_to_hex(color: list[float] | None) -> str | None:
    if not color or len(color) < 3:
        return None
    r = max(0, min(255, int(round(color[0] * 255))))
    g = max(0, min(255, int(round(color[1] * 255))))
    b = max(0, min(255, int(round(color[2] * 255))))
    return f"#{r:02X}{g:02X}{b:02X}"


def _hex_to_color(val: str | None) -> list[float] | None:
    if not val:
        return None
    s = val.strip().lstrip("#")
    if len(s) != 6:
        return None
    try:
        return [
            round(int(s[0:2], 16) / 255.0, 4),
            round(int(s[2:4], 16) / 255.0, 4),
            round(int(s[4:6], 16) / 255.0, 4),
        ]
    except ValueError:
        return None


def export_xfdf(
    annotations: list[AnnotationRecord],
    source_filename: str,
    output_path: Path | str,
) -> Path:
    """Export comments/annotations to standard ``.xfdf`` XML."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    root = ET.Element("xfdf", xmlns=_XFDF_NS, attrib={"xml:space": "preserve"})
    ET.SubElement(root, "f", href=source_filename)
    annots_el = ET.SubElement(root, "annots")

    for rec in annotations:
        tag = _SUBTYPE_TO_XFDF_TAG.get(rec.subtype, rec.subtype.lower())
        attrib: dict[str, str] = {
            "page": str(rec.page_index),
            "rect": ",".join(f"{v:.4f}" for v in rec.rect.as_list()),
        }
        if rec.nm:
            attrib["name"] = rec.nm
        if rec.author:
            attrib["title"] = rec.author
        if rec.subject:
            attrib["subject"] = rec.subject
        if rec.modified:
            attrib["date"] = rec.modified
        if rec.created:
            attrib["creationdate"] = rec.created
        hex_col = _color_to_hex(rec.color)
        if hex_col:
            attrib["color"] = hex_col
        if rec.opacity is not None:
            attrib["opacity"] = f"{rec.opacity:.4f}"
        if rec.quad_points:
            attrib["coords"] = ",".join(f"{v:.4f}" for v in rec.quad_points)
        if rec.irt_nm:
            attrib["inreplyto"] = rec.irt_nm
        if rec.icon_name:
            attrib["icon"] = rec.icon_name

        el = ET.SubElement(annots_el, tag, **attrib)
        if rec.contents:
            c_el = ET.SubElement(el, "contents")
            c_el.text = rec.contents
        if rec.ink_list:
            il_el = ET.SubElement(el, "inklist")
            for stroke in rec.ink_list:
                g_el = ET.SubElement(il_el, "gesture")
                pts = [
                    f"{stroke[i]:.4f},{stroke[i + 1]:.4f}"
                    for i in range(0, len(stroke) - 1, 2)
                ]
                g_el.text = ";".join(pts)

    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    tree.write(out, encoding="utf-8", xml_declaration=True)
    return out


def load_xfdf(xfdf_path: Path | str, target_geoms: list[PageGeometry] | None = None) -> ExtractedBundle:
    """Parse an ``.xfdf`` file into an ``ExtractedBundle`` of annotations."""
    p = Path(xfdf_path)
    tree = ET.parse(p)
    root = tree.getroot()

    def _strip_ns(tag: str) -> str:
        return tag.split("}", 1)[-1] if "}" in tag else tag

    annots_el = None
    src_href = p.name
    for child in root:
        cname = _strip_ns(child.tag).lower()
        if cname == "f":
            src_href = child.attrib.get("href", src_href)
        elif cname == "annots":
            annots_el = child

    records: list[AnnotationRecord] = []
    max_page = 0
    if annots_el is not None:
        for el in annots_el:
            tag = _strip_ns(el.tag).lower()
            subtype = _XFDF_TAG_TO_SUBTYPE.get(tag, tag.capitalize())
            page_idx = int(el.attrib.get("page", "0"))
            max_page = max(max_page, page_idx)
            rect_vals = [float(x) for x in el.attrib.get("rect", "0,0,0,0").split(",")]
            rect = Rect.from_list(rect_vals).normalized()

            coords_attr = el.attrib.get("coords")
            quad_points = (
                [float(x) for x in coords_attr.split(",")] if coords_attr else None
            )
            opacity = (
                float(el.attrib["opacity"]) if "opacity" in el.attrib else None
            )

            contents = ""
            ink_list: list[list[float]] | None = None
            for sub in el:
                sname = _strip_ns(sub.tag).lower()
                if sname == "contents" and sub.text:
                    contents = sub.text
                elif sname == "inklist":
                    ink_list = []
                    for g in sub:
                        if _strip_ns(g.tag).lower() == "gesture" and g.text:
                            nums: list[float] = []
                            for pair in g.text.split(";"):
                                parts = pair.strip().split(",")
                                if len(parts) == 2:
                                    nums.extend([float(parts[0]), float(parts[1])])
                            if nums:
                                ink_list.append(nums)

            records.append(
                AnnotationRecord(
                    page_index=page_idx,
                    subtype=subtype,
                    rect=rect,
                    contents=contents,
                    author=el.attrib.get("title", ""),
                    subject=el.attrib.get("subject", ""),
                    nm=el.attrib.get("name"),
                    created=el.attrib.get("creationdate"),
                    modified=el.attrib.get("date"),
                    color=_hex_to_color(el.attrib.get("color")),
                    opacity=opacity,
                    quad_points=quad_points,
                    ink_list=ink_list,
                    icon_name=el.attrib.get("icon"),
                    irt_nm=el.attrib.get("inreplyto"),
                )
            )

    page_count = max(max_page + 1, len(target_geoms) if target_geoms else 0)
    geoms = (
        target_geoms
        if target_geoms and len(target_geoms) >= page_count
        else [
            PageGeometry(
                page_index=i,
                media_box=Rect(0, 0, 612, 792),
                crop_box=Rect(0, 0, 612, 792),
            )
            for i in range(page_count)
        ]
    )

    return ExtractedBundle(
        source_filename=src_href,
        source_sha256="",
        page_count=page_count,
        page_geometries=geoms,
        outline=[],
        page_labels=[],
        links=[],
        annotations=records,
        metadata=MetadataRecord(),
        donor_pdf_bytes=None,
    )
