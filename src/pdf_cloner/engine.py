"""High-level orchestration engine for PDF Annotation Cloner."""

from __future__ import annotations

import io
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pikepdf

from pdf_cloner.appliers import (
    TransformerCache,
    apply_annotations,
    apply_links,
    apply_metadata,
    apply_outline,
    apply_page_labels,
    make_transformer_cache,
)
from pdf_cloner.bundle import (
    ExtractedBundle,
    export_pdfclone_json,
    export_pdfclone_zip,
    export_xfdf,
    extract_all_from_pdf,
    load_pdfclone_bundle,
    load_xfdf,
)
from pdf_cloner.extractors import (
    build_page_objgen_map,
    expand_page_labels,
    extract_annotations,
    extract_links,
    extract_metadata,
    extract_named_destinations,
    extract_outline,
    extract_page_geometries,
    extract_page_labels,
)
from pdf_cloner.matcher import (
    ProgressCallback,
    auto_match_pages,
    build_identity_mapping,
    estimate_content_transform,
)
from pdf_cloner.models import (
    AlignmentMode,
    AnnotationRecord,
    LinkRecord,
    MetadataRecord,
    OutlineNode,
    PageGeometry,
    PageLabelRule,
    PageMapping,
    TransferCategory,
    TransferOptions,
    TransferReport,
)
from pdf_cloner.pdf_io import default_output_path, open_fitz, open_pikepdf, safe_save_pdf


@dataclass
class PdfInspection:
    """Summary of a PDF's structure and customization counts."""

    path: Path
    page_count: int
    encrypted: bool
    outline_count: int
    page_label_rules: int
    sample_page_labels: list[str]
    link_count: int
    annotation_count: int
    annotation_subtypes: dict[str, int]
    named_dest_count: int
    has_metadata: bool
    page_geometries: list[PageGeometry]
    outline: list[OutlineNode]
    page_labels: list[PageLabelRule]
    links: list[LinkRecord]
    annotations: list[AnnotationRecord]
    metadata: MetadataRecord


def _count_outline_nodes(nodes: list[OutlineNode]) -> int:
    return sum(1 + _count_outline_nodes(n.children) for n in nodes)


class TransferEngine:
    """Main entry point for inspecting, matching, transferring, and exporting/importing."""

    def inspect_pdf(self, path: Path | str, password: str = "") -> PdfInspection:
        """Inspect a PDF and extract all customization summaries."""
        p = Path(path)
        with open_pikepdf(p, password) as pdf:
            page_map = build_page_objgen_map(pdf)
            geoms = extract_page_geometries(pdf)
            named_dests = extract_named_destinations(pdf, page_map)
            outline = extract_outline(pdf, page_map, named_dests)
            labels = extract_page_labels(pdf)
            expanded_labels = expand_page_labels(labels, len(pdf.pages))
            links = extract_links(pdf, page_map, named_dests)
            annots = extract_annotations(pdf)
            meta = extract_metadata(pdf, page_map, named_dests)
            subtype_counts = dict(Counter(a.subtype for a in annots))
            return PdfInspection(
                path=p,
                page_count=len(pdf.pages),
                encrypted=pdf.is_encrypted,
                outline_count=_count_outline_nodes(outline),
                page_label_rules=len(labels),
                sample_page_labels=expanded_labels,
                link_count=len(links),
                annotation_count=len(annots),
                annotation_subtypes=subtype_counts,
                named_dest_count=len(named_dests),
                has_metadata=bool(meta.docinfo or meta.page_layout or meta.page_mode),
                page_geometries=geoms,
                outline=outline,
                page_labels=labels,
                links=links,
                annotations=annots,
                metadata=meta,
            )

    def auto_match(
        self,
        source_path: Path | str,
        target_path: Path | str,
        *,
        source_password: str = "",
        target_password: str = "",
        progress_cb: ProgressCallback | None = None,
    ) -> PageMapping:
        """Run automatic visual + text page matching."""
        return auto_match_pages(
            source_path,
            target_path,
            src_password=source_password,
            tgt_password=target_password,
            progress_cb=progress_cb,
        )

    def _populate_content_transforms(
        self,
        source_path: Path | str,
        target_path: Path | str,
        mapping: PageMapping,
        pages_needed: set[int],
        *,
        source_password: str = "",
        target_password: str = "",
    ) -> None:
        """Compute content-aware visual transforms only for mapped pages that need them."""
        to_compute = [
            e
            for e in mapping.entries
            if e.target_page is not None
            and e.source_page in pages_needed
            and e.visual_transform is None
        ]
        if not to_compute:
            return
        src_doc = open_fitz(source_path, source_password)
        tgt_doc = open_fitz(target_path, target_password)
        try:
            for entry in to_compute:
                assert entry.target_page is not None
                entry.visual_transform = estimate_content_transform(
                    src_doc, tgt_doc, entry.source_page, entry.target_page
                )
        finally:
            src_doc.close()
            tgt_doc.close()

    def _collect_needed_source_pages(
        self,
        outline: list[OutlineNode],
        links: list[LinkRecord],
        annotations: list[AnnotationRecord],
        metadata: MetadataRecord | None,
    ) -> set[int]:
        pages: set[int] = set()
        for lnk in links:
            pages.add(lnk.page_index)
            if lnk.dest and lnk.dest.page_index is not None:
                pages.add(lnk.dest.page_index)
        for ann in annotations:
            pages.add(ann.page_index)

        def _walk(nodes: list[OutlineNode]) -> None:
            for n in nodes:
                if n.dest and n.dest.page_index is not None:
                    pages.add(n.dest.page_index)
                _walk(n.children)

        _walk(outline)
        if metadata:
            for spec in metadata.named_destinations.values():
                if spec.page_index is not None:
                    pages.add(spec.page_index)
        return pages

    def transfer(
        self,
        source_path: Path | str,
        target_path: Path | str,
        output_path: Path | str | None = None,
        *,
        mapping: PageMapping | None = None,
        options: TransferOptions | None = None,
        source_password: str = "",
        target_password: str = "",
    ) -> TransferReport:
        """Transfer customizations from ``source_path`` to ``target_path``."""
        src_p = Path(source_path)
        tgt_p = Path(target_path)
        opts = options or TransferOptions()
        report = TransferReport(dry_run=opts.dry_run)

        with (
            open_pikepdf(src_p, source_password) as src_pdf,
            open_pikepdf(tgt_p, target_password) as tgt_pdf,
        ):
            src_count = len(src_pdf.pages)
            tgt_count = len(tgt_pdf.pages)
            page_map = mapping or build_identity_mapping(src_count, tgt_count)

            report.mapped_pages = page_map.mapped_count()
            report.unmapped_pages = src_count - report.mapped_pages

            src_obj_map = build_page_objgen_map(src_pdf)
            src_geoms = extract_page_geometries(src_pdf)
            named_dests = extract_named_destinations(src_pdf, src_obj_map)

            outline = (
                extract_outline(src_pdf, src_obj_map, named_dests)
                if TransferCategory.OUTLINE in opts.categories
                else []
            )
            page_labels = (
                extract_page_labels(src_pdf)
                if TransferCategory.PAGE_LABELS in opts.categories
                else []
            )
            links = (
                extract_links(src_pdf, src_obj_map, named_dests)
                if TransferCategory.LINKS in opts.categories
                else []
            )
            annotations = (
                extract_annotations(src_pdf)
                if TransferCategory.ANNOTATIONS in opts.categories
                else []
            )
            metadata = (
                extract_metadata(src_pdf, src_obj_map, named_dests)
                if TransferCategory.METADATA in opts.categories
                else None
            )

            if opts.alignment_mode == AlignmentMode.CONTENT_AWARE:
                needed = self._collect_needed_source_pages(
                    outline, links, annotations, metadata
                )
                self._populate_content_transforms(
                    src_p,
                    tgt_p,
                    page_map,
                    needed,
                    source_password=source_password,
                    target_password=target_password,
                )

            tcache = make_transformer_cache(
                src_geoms, tgt_pdf, page_map, opts.alignment_mode
            )

            apply_outline(tgt_pdf, outline, page_map, tcache, opts, report)
            apply_page_labels(tgt_pdf, page_labels, src_count, page_map, opts, report)
            apply_links(tgt_pdf, links, src_pdf, page_map, tcache, opts, report)
            apply_annotations(
                tgt_pdf, annotations, src_pdf, page_map, tcache, opts, report
            )
            apply_metadata(tgt_pdf, metadata, page_map, tcache, opts, report)

            final_out = (
                Path(output_path)
                if output_path is not None
                else (tgt_p if opts.in_place else default_output_path(tgt_p))
            )
            report.output_path = final_out

            if not opts.dry_run:
                saved_path, backup_path = safe_save_pdf(
                    tgt_pdf,
                    tgt_p,
                    final_out,
                    in_place=opts.in_place,
                )
                report.output_path = saved_path
                report.backup_path = backup_path

        return report

    def export_bundle(
        self,
        source_path: Path | str,
        output_path: Path | str,
        *,
        categories: set[TransferCategory] | None = None,
        source_password: str = "",
    ) -> Path:
        """Export customizations from ``source_path`` to ``.pdfclone.zip``, ``.pdfclone.json``, or ``.xfdf``."""
        src_p = Path(source_path)
        out_p = Path(output_path)
        lower = out_p.name.lower()

        is_xfdf = lower.endswith(".xfdf")
        is_zip = lower.endswith(".pdfclone.zip") or lower.endswith(".zip")

        with open_pikepdf(src_p, source_password) as src_pdf:
            bundle = extract_all_from_pdf(
                src_pdf,
                src_p,
                categories=categories,
                include_donor_pdf=is_zip,
            )

        if is_xfdf:
            return export_xfdf(bundle.annotations, src_p.name, out_p)
        if is_zip:
            return export_pdfclone_zip(bundle, out_p)
        return export_pdfclone_json(bundle, out_p)

    def import_bundle(
        self,
        bundle_path: Path | str,
        target_path: Path | str,
        output_path: Path | str | None = None,
        *,
        mapping: PageMapping | None = None,
        options: TransferOptions | None = None,
        target_password: str = "",
    ) -> TransferReport:
        """Import a ``.pdfclone.zip``, ``.pdfclone.json``, or ``.xfdf`` onto ``target_path``."""
        b_p = Path(bundle_path)
        tgt_p = Path(target_path)
        opts = options or TransferOptions()
        report = TransferReport(dry_run=opts.dry_run)

        with open_pikepdf(tgt_p, target_password) as tgt_pdf:
            tgt_geoms = extract_page_geometries(tgt_pdf)
            tgt_count = len(tgt_pdf.pages)

            if b_p.name.lower().endswith(".xfdf"):
                bundle = load_xfdf(b_p, target_geoms=tgt_geoms)
            else:
                bundle = load_pdfclone_bundle(b_p)

            src_count = max(bundle.page_count, len(bundle.page_geometries), 1)
            page_map = mapping or build_identity_mapping(src_count, tgt_count)
            report.mapped_pages = page_map.mapped_count()
            report.unmapped_pages = src_count - report.mapped_pages

            src_geoms = bundle.page_geometries or [
                tgt_geoms[min(i, tgt_count - 1)] for i in range(src_count)
            ]

            mode = opts.alignment_mode
            if mode == AlignmentMode.CONTENT_AWARE:
                # No source PDF page images in portable bundle; fall back to PAGE_BOX
                mode = AlignmentMode.PAGE_BOX

            tcache = TransformerCache(
                src_geoms=src_geoms,
                tgt_geoms=tgt_geoms,
                mapping=page_map,
                mode=mode,
            )

            donor_pdf: pikepdf.Pdf | None = None
            try:
                if bundle.donor_pdf_bytes:
                    donor_pdf = pikepdf.open(io.BytesIO(bundle.donor_pdf_bytes))

                apply_outline(tgt_pdf, bundle.outline, page_map, tcache, opts, report)
                apply_page_labels(
                    tgt_pdf, bundle.page_labels, src_count, page_map, opts, report
                )
                apply_links(
                    tgt_pdf, bundle.links, donor_pdf, page_map, tcache, opts, report
                )
                apply_annotations(
                    tgt_pdf,
                    bundle.annotations,
                    donor_pdf,
                    page_map,
                    tcache,
                    opts,
                    report,
                )
                apply_metadata(
                    tgt_pdf, bundle.metadata, page_map, tcache, opts, report
                )
            finally:
                if donor_pdf is not None:
                    donor_pdf.close()

            final_out = (
                Path(output_path)
                if output_path is not None
                else (tgt_p if opts.in_place else default_output_path(tgt_p))
            )
            report.output_path = final_out

            if not opts.dry_run:
                saved_path, backup_path = safe_save_pdf(
                    tgt_pdf,
                    tgt_p,
                    final_out,
                    in_place=opts.in_place,
                )
                report.output_path = saved_path
                report.backup_path = backup_path

        return report

    def batch_transfer(
        self,
        pairs: list[tuple[Path, Path, Path | None]],
        *,
        auto_match: bool = False,
        options: TransferOptions | None = None,
    ) -> list[tuple[Path, Path, TransferReport | Exception]]:
        """Process multiple ``(source, target, output)`` pairs."""
        results: list[tuple[Path, Path, TransferReport | Exception]] = []
        for src, tgt, out in pairs:
            try:
                mapping = self.auto_match(src, tgt) if auto_match else None
                rep = self.transfer(src, tgt, out, mapping=mapping, options=options)
                results.append((src, tgt, rep))
            except Exception as exc:  # noqa: BLE001
                results.append((src, tgt, exc))
        return results


def load_mapping_file(path: Path | str) -> PageMapping:
    """Load a ``PageMapping`` JSON file."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return PageMapping.from_dict(data)


def save_mapping_file(mapping: PageMapping, path: Path | str) -> Path:
    """Save a ``PageMapping`` JSON file."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(mapping.to_dict(), indent=2), encoding="utf-8")
    return p
