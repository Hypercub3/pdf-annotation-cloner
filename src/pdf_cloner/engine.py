"""High-level orchestration engine for PDF Annotation Cloner."""

from __future__ import annotations

import difflib
import io
import json
import os
import re
import threading
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Literal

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
    build_offset_mapping,
    estimate_content_transform,
    parse_range_rules,
)
from pdf_cloner.models import (
    AlignmentMode,
    AnnotationRecord,
    BatchJob,
    BatchJobResult,
    BatchJobStatus,
    BatchMappingMode,
    LinkRecord,
    MetadataRecord,
    OutlineNode,
    PageGeometry,
    PageLabelRule,
    PageMapping,
    PairMatchKind,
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
                tgt_p
                if opts.in_place
                else (Path(output_path) if output_path is not None else default_output_path(tgt_p))
            )
            report.output_path = final_out

            if not opts.dry_run:
                saved_path, backup_path = safe_save_pdf(
                    tgt_pdf,
                    tgt_p,
                    final_out,
                    in_place=opts.in_place,
                    create_backup=opts.create_backup,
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
                tgt_p
                if opts.in_place
                else (Path(output_path) if output_path is not None else default_output_path(tgt_p))
            )
            report.output_path = final_out

            if not opts.dry_run:
                saved_path, backup_path = safe_save_pdf(
                    tgt_pdf,
                    tgt_p,
                    final_out,
                    in_place=opts.in_place,
                    create_backup=opts.create_backup,
                )
                report.output_path = saved_path
                report.backup_path = backup_path

        return report

    def run_batch_job(
        self,
        job: BatchJob,
        options: TransferOptions | None = None,
        *,
        progress_cb: ProgressCallback | None = None,
    ) -> TransferReport:
        """Execute a single ``BatchJob`` (PDF transfer or portable bundle import)."""
        if job.source_path is None or job.target_path is None:
            raise ValueError("Both source_path and target_path are required for a batch job.")
        src = Path(job.source_path)
        tgt = Path(job.target_path)
        if not src.is_file():
            raise FileNotFoundError(f"Source file not found: {src}")
        if not tgt.is_file():
            raise FileNotFoundError(f"Target file not found: {tgt}")

        base_opts = options or TransferOptions()
        eff_opts = replace(
            base_opts,
            in_place=(
                job.in_place_override
                if job.in_place_override is not None
                else base_opts.in_place
            ),
            create_backup=(
                job.create_backup_override
                if job.create_backup_override is not None
                else base_opts.create_backup
            ),
        )

        mapping: PageMapping | None = job.mapping
        if mapping is None:
            if job.map_file is not None:
                mapping = load_mapping_file(job.map_file)
            elif job.mapping_mode == BatchMappingMode.AUTO_MATCH and not job.is_bundle:
                mapping = self.auto_match(
                    src,
                    tgt,
                    source_password=job.source_password,
                    target_password=job.target_password,
                    progress_cb=progress_cb,
                )
                job.mapping = mapping
            elif job.mapping_mode in (BatchMappingMode.OFFSET, BatchMappingMode.RANGES):
                with open_pikepdf(tgt, job.target_password) as tp:
                    tc = len(tp.pages)
                if job.is_bundle:
                    b_data = (
                        load_xfdf(src)
                        if src.name.lower().endswith(".xfdf")
                        else load_pdfclone_bundle(src)
                    )
                    sc = max(b_data.page_count, len(b_data.page_geometries), 1)
                else:
                    with open_pikepdf(src, job.source_password) as sp:
                        sc = len(sp.pages)
                if job.mapping_mode == BatchMappingMode.OFFSET:
                    mapping = build_offset_mapping(sc, tc, job.offset)
                else:
                    mapping = parse_range_rules(job.ranges, sc, tc)

        if job.is_bundle:
            return self.import_bundle(
                src,
                tgt,
                job.output_path,
                mapping=mapping,
                options=eff_opts,
                target_password=job.target_password,
            )
        return self.transfer(
            src,
            tgt,
            job.output_path,
            mapping=mapping,
            options=eff_opts,
            source_password=job.source_password,
            target_password=job.target_password,
        )

    def run_batch(
        self,
        jobs: list[BatchJob],
        *,
        options: TransferOptions | None = None,
        progress_cb: Callable[[int, int, str], None] | None = None,
        item_cb: Callable[[BatchJobResult], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> list[BatchJobResult]:
        """Execute a list of ``BatchJob`` items with progress and cancellation support."""
        results: list[BatchJobResult] = []
        total = len(jobs)
        for idx, job in enumerate(jobs):
            if cancel_event is not None and cancel_event.is_set():
                job.status = BatchJobStatus.CANCELLED
                job.error = "Cancelled"
                res = BatchJobResult(index=idx, job=job, cancelled=True)
                results.append(res)
                if item_cb is not None:
                    item_cb(res)
                continue

            job.status = BatchJobStatus.RUNNING
            job.error = ""
            src_name = job.source_path.name if job.source_path else "?"
            if progress_cb is not None:
                progress_cb(idx, total, f"Processing {idx + 1}/{total}: {src_name}")

            try:
                rep = self.run_batch_job(job, options=options)
                job.report = rep
                job.status = (
                    BatchJobStatus.DRY_RUN_OK if rep.dry_run else BatchJobStatus.DONE
                )
                res = BatchJobResult(index=idx, job=job, report=rep)
            except Exception as exc:  # noqa: BLE001
                job.status = BatchJobStatus.FAILED
                job.error = str(exc)
                res = BatchJobResult(index=idx, job=job, error=exc)

            results.append(res)
            if item_cb is not None:
                item_cb(res)

        if progress_cb is not None:
            progress_cb(total, total, "Batch complete")
        return results

    def batch_transfer(
        self,
        pairs: list[tuple[Path, Path, Path | None]],
        *,
        auto_match: bool = False,
        options: TransferOptions | None = None,
    ) -> list[tuple[Path, Path, TransferReport | Exception]]:
        """Process multiple ``(source, target, output)`` pairs."""
        mode = BatchMappingMode.AUTO_MATCH if auto_match else BatchMappingMode.IDENTITY
        jobs = [
            BatchJob(
                source_path=src,
                target_path=tgt,
                output_path=out,
                mapping_mode=mode,
            )
            for src, tgt, out in pairs
        ]
        batch_results = self.run_batch(jobs, options=options)
        out_list: list[tuple[Path, Path, TransferReport | Exception]] = []
        for r in batch_results:
            assert r.job.source_path is not None and r.job.target_path is not None
            outcome: TransferReport | Exception = (
                r.report if r.report is not None else (r.error or RuntimeError("Cancelled"))
            )
            out_list.append((r.job.source_path, r.job.target_path, outcome))
        return out_list


def _source_key_for_path(rel_path: Path) -> str | None:
    """Return a lowercased relative stem key for PDF or portable bundle files."""
    name_lower = rel_path.name.lower()
    for suffix in (".pdfclone.zip", ".pdfclone.json"):
        if name_lower.endswith(suffix):
            stem = rel_path.name[: -len(suffix)]
            return (rel_path.parent / stem).as_posix().lower()
    if name_lower.endswith((".pdf", ".xfdf")):
        return rel_path.with_suffix("").as_posix().lower()
    return None


def norm_path_key(path: Path) -> str:
    """Return a canonical, case-normalized key for comparing paths reliably on Windows."""
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    return os.path.normcase(str(resolved))


def is_supported_source_file(path: Path) -> bool:
    """Return True if ``path`` has a supported source PDF or portable bundle extension."""
    lower = path.name.lower()
    return lower.endswith((".pdf", ".pdfclone.zip", ".pdfclone.json", ".xfdf"))


def is_supported_target_file(path: Path) -> bool:
    """Return True if ``path`` is a supported target PDF file."""
    return path.name.lower().endswith(".pdf")


def collect_dropped_files(
    paths: Sequence[Path],
    *,
    role: Literal["source", "target"],
    recursive: bool = True,
    existing: Iterable[Path] = (),
) -> tuple[list[Path], int, int]:
    """Expand files and folders into supported, deduplicated file paths.

    Returns ``(added_files, skipped_duplicates, skipped_unsupported)``.
    """
    is_valid = is_supported_source_file if role == "source" else is_supported_target_file
    seen: set[str] = {norm_path_key(p) for p in existing}
    added: list[Path] = []
    skipped_dups = 0
    skipped_unsupported = 0

    def _consider(p: Path) -> None:
        nonlocal skipped_dups, skipped_unsupported
        if not p.is_file():
            return
        if not is_valid(p):
            skipped_unsupported += 1
            return
        key = norm_path_key(p)
        if key in seen:
            skipped_dups += 1
            return
        seen.add(key)
        added.append(p)

    for raw in paths:
        if raw.is_dir():
            iterator = raw.rglob("*") if recursive else raw.iterdir()
            files_in_dir = sorted(
                (p for p in iterator if p.is_file()),
                key=lambda p: p.as_posix().lower(),
            )
            for child in files_in_dir:
                _consider(child)
        elif raw.is_file():
            _consider(raw)
        else:
            skipped_unsupported += 1

    return added, skipped_dups, skipped_unsupported


def extract_file_stem(path: Path) -> str:
    """Strip PDF or multi-part portable bundle extensions while preserving original casing."""
    name = path.name
    lower = name.lower()
    for suffix in (".pdfclone.zip", ".pdfclone.json", ".pdf", ".xfdf"):
        if lower.endswith(suffix):
            return name[: -len(suffix)]
    return path.stem


_STATUS_TAG_WORDS = (
    r"finished|final|ocr(?:ed|'d)?|clean(?:ed)?|fix(?:ed)?|annotated|bookmarked|"
    r"bookmarks|linked|repaired|deskewed|compressed|optimized|optimised|hq|lq|"
    r"scan(?:ned)?|searchable|original|raw|draft|wip|done|edited|updated|cloned|"
    r"copy|new|old|v\d+(?:\.\d+)?|rev\s*\d+"
)
_TRAILING_BRACKET_STATUS_RE = re.compile(
    rf"(?:\s*[\(\[\{{]\s*(?:{_STATUS_TAG_WORDS})(?:[\s,/_+\-]*(?:{_STATUS_TAG_WORDS}))*\s*[\)\]\}}])+\s*$",
    re.IGNORECASE,
)
_TRAILING_SEP_STATUS_RE = re.compile(
    rf"(?:[\s_\-\u2013\u2014]+(?:{_STATUS_TAG_WORDS}))+\s*$",
    re.IGNORECASE,
)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "at",
        "by",
        "for",
        "from",
        "in",
        "of",
        "on",
        "or",
        "the",
        "to",
        "with",
    }
)


def normalize_book_stem(stem: str) -> str:
    """Normalize a book filename stem by stripping workflow tags and punctuation."""
    s = stem.strip()
    # Iteratively peel off trailing status tags like "(Finished)", "[OCR]", "_cloned"
    prev = None
    while s != prev:
        prev = s
        stripped = _TRAILING_BRACKET_STATUS_RE.sub("", s).strip()
        if stripped:
            s = stripped
        stripped2 = _TRAILING_SEP_STATUS_RE.sub("", s).strip()
        if stripped2:
            s = stripped2
    # Remove apostrophes before word splitting so "Scarne's" -> "scarnes" rather than "scarne s"
    s = s.lower().replace("'", "").replace("\u2019", "")
    s = _NON_ALNUM_RE.sub(" ", s).strip()
    return s


def compute_stem_similarity(stem_a: str, stem_b: str) -> float:
    """Compute a [0.0, 1.0] similarity score between two filename stems.

    Combines character sequence similarity with stop-word-aware token Jaccard so
    distinct books sharing a generic phrase (e.g., 'Encyclopedia of Card Games')
    do not falsely pair, while subtitle/edition variations still match reliably.
    """
    na = normalize_book_stem(stem_a)
    nb = normalize_book_stem(stem_b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0

    seq_ratio = difflib.SequenceMatcher(None, na, nb).ratio()

    tokens_a = set(na.split())
    tokens_b = set(nb.split())
    sig_a = {t for t in tokens_a if t not in _STOP_WORDS} or tokens_a
    sig_b = {t for t in tokens_b if t not in _STOP_WORDS} or tokens_b

    # Soft token Jaccard: exact matches count 1.0, minor typos/plurals (ratio >= 0.78) count proportionally
    exact_shared = sig_a & sig_b
    rem_a = sig_a - exact_shared
    rem_b = sig_b - exact_shared
    soft_matches = float(len(exact_shared))
    if rem_a and rem_b:
        pair_scores: list[tuple[float, str, str]] = []
        for ta in rem_a:
            for tb in rem_b:
                r = difflib.SequenceMatcher(None, ta, tb).ratio()
                if r >= 0.78:
                    pair_scores.append((r, ta, tb))
        pair_scores.sort(reverse=True)
        used_a: set[str] = set()
        used_b: set[str] = set()
        for r, ta, tb in pair_scores:
            if ta not in used_a and tb not in used_b:
                used_a.add(ta)
                used_b.add(tb)
                soft_matches += r

    denom = len(sig_a) + len(sig_b) - soft_matches
    token_jaccard = (soft_matches / denom) if denom > 0 else 0.0

    score = 0.45 * seq_ratio + 0.55 * token_jaccard

    # Prefix / subtitle boost: e.g. "The Card Games Bible" vs
    # "The Card Games Bible Over 150 Games and Tricks"
    shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
    shorter_sig = sig_a if len(na) <= len(nb) else sig_b
    if len(shorter_sig) >= 2 and longer.startswith(shorter + " "):
        # Strong prefix match on at least 2 distinctive words
        prefix_score = min(0.95, 0.78 + 0.17 * (len(shorter) / max(len(longer), 1)))
        score = max(score, prefix_score)

    return min(0.99, max(0.0, score))


def auto_pair_files(
    sources: Sequence[Path],
    targets: Sequence[Path],
    *,
    existing_jobs: Sequence[BatchJob] = (),
    fuzzy_threshold: float = 0.72,
    default_mapping_mode: BatchMappingMode = BatchMappingMode.IDENTITY,
    default_offset: int = 0,
    default_ranges: str = "",
) -> list[BatchJob]:
    """Auto-pair source files and target PDFs using multi-tier matching.

    Tiers:
      0. Preserve pinned manual pairs whose source & target remain in the pools.
      1. Exact case-insensitive stem match (PDF sources preferred over bundles).
      2. Normalized stem match (ignoring tags like ``(Finished)``, ``[OCR]``, ``_cloned``).
      3. Greedy 1-to-1 fuzzy similarity match above ``fuzzy_threshold``.

    Existing job settings (mapping, output path, enabled flag, status, report) are
    preserved whenever the same ``(source, target)`` pair remains linked.
    """
    src_by_key: dict[str, Path] = {}
    src_order: dict[str, int] = {}
    for idx, p in enumerate(sources):
        k = norm_path_key(p)
        if k not in src_by_key:
            src_by_key[k] = p
            src_order[k] = idx

    tgt_by_key: dict[str, Path] = {}
    for p in targets:
        k = norm_path_key(p)
        if k not in tgt_by_key:
            tgt_by_key[k] = p

    existing_by_pair: dict[tuple[str, str], BatchJob] = {}
    for job in existing_jobs:
        if job.source_path is not None and job.target_path is not None:
            pair_k = (norm_path_key(job.source_path), norm_path_key(job.target_path))
            existing_by_pair.setdefault(pair_k, job)

    used_src: set[str] = set()
    used_tgt: set[str] = set()
    pinned_results: list[BatchJob] = []

    # Tier 0: Preserve pinned manual pairs whose files are still in both pools
    for job in existing_jobs:
        if not job.pair_pinned or job.source_path is None or job.target_path is None:
            continue
        sk = norm_path_key(job.source_path)
        tk = norm_path_key(job.target_path)
        if sk in src_by_key and tk in tgt_by_key and sk not in used_src and tk not in used_tgt:
            job.source_path = src_by_key[sk]
            job.target_path = tgt_by_key[tk]
            used_src.add(sk)
            used_tgt.add(tk)
            pinned_results.append(job)

    auto_results: list[tuple[int, BatchJob]] = []

    def _make_or_reuse_job(
        sk: str,
        tk: str,
        match_kind: PairMatchKind,
        confidence: float,
    ) -> BatchJob:
        prev = existing_by_pair.get((sk, tk))
        if prev is not None:
            prev.source_path = src_by_key[sk]
            prev.target_path = tgt_by_key[tk]
            prev.pair_match_kind = match_kind
            prev.pair_confidence = confidence
            return prev
        return BatchJob(
            source_path=src_by_key[sk],
            target_path=tgt_by_key[tk],
            mapping_mode=default_mapping_mode,
            offset=default_offset,
            ranges=default_ranges,
            pair_match_kind=match_kind,
            pair_confidence=confidence,
            pair_pinned=False,
        )

    # Order source keys so PDFs beat bundles on exact/normalized stem ties
    remaining_src_keys = [
        k for k in src_by_key if k not in used_src
    ]
    remaining_src_keys.sort(
        key=lambda k: (0 if src_by_key[k].suffix.lower() == ".pdf" else 1, src_order[k])
    )
    remaining_tgt_keys = [k for k in tgt_by_key if k not in used_tgt]

    # Tier 1: Exact case-insensitive stem match
    tgt_by_exact: dict[str, list[str]] = {}
    for tk in remaining_tgt_keys:
        stem_low = extract_file_stem(tgt_by_key[tk]).lower()
        tgt_by_exact.setdefault(stem_low, []).append(tk)

    for sk in list(remaining_src_keys):
        stem_low = extract_file_stem(src_by_key[sk]).lower()
        candidates = tgt_by_exact.get(stem_low)
        while candidates and candidates[0] in used_tgt:
            candidates.pop(0)
        if candidates:
            tk = candidates.pop(0)
            used_src.add(sk)
            used_tgt.add(tk)
            auto_results.append((src_order[sk], _make_or_reuse_job(sk, tk, PairMatchKind.EXACT, 1.0)))

    # Tier 2: Normalized stem match
    remaining_src_keys = [k for k in remaining_src_keys if k not in used_src]
    remaining_tgt_keys = [k for k in remaining_tgt_keys if k not in used_tgt]

    tgt_by_norm: dict[str, list[str]] = {}
    for tk in remaining_tgt_keys:
        norm = normalize_book_stem(extract_file_stem(tgt_by_key[tk]))
        if norm:
            tgt_by_norm.setdefault(norm, []).append(tk)

    for sk in list(remaining_src_keys):
        norm = normalize_book_stem(extract_file_stem(src_by_key[sk]))
        if not norm:
            continue
        candidates = tgt_by_norm.get(norm)
        while candidates and candidates[0] in used_tgt:
            candidates.pop(0)
        if candidates:
            tk = candidates.pop(0)
            used_src.add(sk)
            used_tgt.add(tk)
            auto_results.append(
                (src_order[sk], _make_or_reuse_job(sk, tk, PairMatchKind.NORMALIZED, 1.0))
            )

    # Tier 3: Greedy best-first fuzzy similarity match
    remaining_src_keys = [k for k in remaining_src_keys if k not in used_src]
    remaining_tgt_keys = [k for k in remaining_tgt_keys if k not in used_tgt]

    scored: list[tuple[float, int, str, str]] = []
    for sk in remaining_src_keys:
        s_stem = extract_file_stem(src_by_key[sk])
        for tk in remaining_tgt_keys:
            t_stem = extract_file_stem(tgt_by_key[tk])
            sim = compute_stem_similarity(s_stem, t_stem)
            if sim >= fuzzy_threshold:
                scored.append((sim, -src_order[sk], sk, tk))

    scored.sort(reverse=True)
    for sim, _neg_ord, sk, tk in scored:
        if sk in used_src or tk in used_tgt:
            continue
        used_src.add(sk)
        used_tgt.add(tk)
        auto_results.append(
            (src_order[sk], _make_or_reuse_job(sk, tk, PairMatchKind.FUZZY, sim))
        )

    auto_results.sort(key=lambda pair: pair[0])
    return pinned_results + [job for _, job in auto_results]


def classify_file_pair(
    source_path: Path,
    target_path: Path,
    *,
    fuzzy_threshold: float = 0.72,
) -> tuple[PairMatchKind, float]:
    """Classify how well ``source_path`` and ``target_path`` match by filename."""
    s_stem = extract_file_stem(source_path)
    t_stem = extract_file_stem(target_path)
    if s_stem.lower() == t_stem.lower():
        return PairMatchKind.EXACT, 1.0
    ns = normalize_book_stem(s_stem)
    nt = normalize_book_stem(t_stem)
    if ns and ns == nt:
        return PairMatchKind.NORMALIZED, 1.0
    sim = compute_stem_similarity(s_stem, t_stem)
    if sim >= fuzzy_threshold:
        return PairMatchKind.FUZZY, sim
    return PairMatchKind.MANUAL, sim


def auto_pair_pools(
    unpaired_sources: Sequence[Path],
    unpaired_targets: Sequence[Path],
    *,
    fuzzy_threshold: float = 0.72,
    default_mapping_mode: BatchMappingMode = BatchMappingMode.IDENTITY,
    default_offset: int = 0,
    default_ranges: str = "",
) -> tuple[list[BatchJob], list[Path], list[Path]]:
    """Auto-pair files from unpaired Source and Target pools.

    Returns ``(paired_jobs, remaining_sources, remaining_targets)`` where matched
    files are returned as ``BatchJob`` objects and unmatched files remain in
    their respective lists in original order.
    """
    paired_jobs = auto_pair_files(
        unpaired_sources,
        unpaired_targets,
        fuzzy_threshold=fuzzy_threshold,
        default_mapping_mode=default_mapping_mode,
        default_offset=default_offset,
        default_ranges=default_ranges,
    )

    paired_src_keys = {
        norm_path_key(j.source_path) for j in paired_jobs if j.source_path is not None
    }
    paired_tgt_keys = {
        norm_path_key(j.target_path) for j in paired_jobs if j.target_path is not None
    }

    remaining_sources: list[Path] = []
    seen_src: set[str] = set()
    for p in unpaired_sources:
        k = norm_path_key(p)
        if k not in paired_src_keys and k not in seen_src:
            seen_src.add(k)
            remaining_sources.append(p)

    remaining_targets: list[Path] = []
    seen_tgt: set[str] = set()
    for p in unpaired_targets:
        k = norm_path_key(p)
        if k not in paired_tgt_keys and k not in seen_tgt:
            seen_tgt.add(k)
            remaining_targets.append(p)

    return paired_jobs, remaining_sources, remaining_targets


def pair_pools_in_order(
    unpaired_sources: Sequence[Path],
    unpaired_targets: Sequence[Path],
    *,
    default_mapping_mode: BatchMappingMode = BatchMappingMode.IDENTITY,
    default_offset: int = 0,
    default_ranges: str = "",
) -> tuple[list[BatchJob], list[Path], list[Path]]:
    """Pair unpaired Source and Target pools 1-to-1 in their current order.

    Returns ``(paired_jobs, remaining_sources, remaining_targets)``.
    """
    count = min(len(unpaired_sources), len(unpaired_targets))
    paired_jobs: list[BatchJob] = []
    for s_path, t_path in zip(unpaired_sources[:count], unpaired_targets[:count]):
        kind, conf = classify_file_pair(s_path, t_path)
        paired_jobs.append(
            BatchJob(
                source_path=s_path,
                target_path=t_path,
                mapping_mode=default_mapping_mode,
                offset=default_offset,
                ranges=default_ranges,
                pair_match_kind=kind,
                pair_confidence=conf,
                pair_pinned=(kind == PairMatchKind.MANUAL),
            )
        )
    return paired_jobs, list(unpaired_sources[count:]), list(unpaired_targets[count:])


@dataclass
class FolderPairScan:
    """Full scan result for pairing files between a Source folder and a Target folder."""

    source_files: list[Path]
    target_files: list[Path]
    paired_jobs: list[BatchJob]
    unpaired_sources: list[Path]
    unpaired_targets: list[Path]


def scan_folder_pair(
    source_dir: Path | str,
    target_dir: Path | str,
    output_dir: Path | str | None = None,
    *,
    recursive: bool = False,
    include_bundles: bool = True,
    mapping_mode: BatchMappingMode = BatchMappingMode.IDENTITY,
    offset: int = 0,
    ranges: str = "",
    fuzzy_threshold: float = 0.72,
) -> FolderPairScan:
    """Scan ``source_dir`` and ``target_dir`` for all supported files and auto-pair them.

    Pairing runs in two passes:
      1. Exact relative-path stem matches (preferring PDFs over bundles, preserving
         deterministic subfolder matching when ``recursive=True``).
      2. Multi-tier ``auto_pair_files`` (Exact stem -> Normalized stem -> Fuzzy
         similarity) on all remaining files.

    Unmatched source files and target PDFs are preserved in ``unpaired_sources`` and
    ``unpaired_targets`` so GUI callers can display every file in both folders.
    """
    src_root = Path(source_dir)
    tgt_root = Path(target_dir)
    out_root = Path(output_dir) if output_dir is not None else None
    if not src_root.is_dir() or not tgt_root.is_dir():
        return FolderPairScan([], [], [], [], [])

    def _is_valid_source(path: Path) -> bool:
        if path.suffix.lower() == ".pdf":
            return True
        return include_bundles and is_supported_source_file(path)

    tgt_iter = tgt_root.rglob("*") if recursive else tgt_root.iterdir()
    target_files = sorted(
        (p for p in tgt_iter if p.is_file() and is_supported_target_file(p)),
        key=lambda p: p.relative_to(tgt_root).as_posix().lower(),
    )
    src_iter = src_root.rglob("*") if recursive else src_root.iterdir()
    source_files = sorted(
        (p for p in src_iter if p.is_file() and _is_valid_source(p)),
        key=lambda p: p.relative_to(src_root).as_posix().lower(),
    )

    tgt_rel_by_key: dict[str, Path] = {}
    targets_by_rel_key: dict[str, tuple[Path, Path]] = {}
    for p in target_files:
        rel = p.relative_to(tgt_root)
        tgt_rel_by_key[norm_path_key(p)] = rel
        rel_key = rel.with_suffix("").as_posix().lower()
        targets_by_rel_key.setdefault(rel_key, (p, rel))

    pdf_sources: dict[str, Path] = {}
    bundle_sources: dict[str, Path] = {}
    for p in source_files:
        rel = p.relative_to(src_root)
        rel_key = _source_key_for_path(rel)
        if rel_key is None or rel_key not in targets_by_rel_key:
            continue
        if p.suffix.lower() == ".pdf":
            pdf_sources.setdefault(rel_key, p)
        elif include_bundles:
            bundle_sources.setdefault(rel_key, p)

    def _out_path_for_target(tgt_file: Path) -> Path | None:
        if out_root is None:
            return None
        tgt_rel = tgt_rel_by_key[norm_path_key(tgt_file)]
        return out_root / tgt_rel.parent / f"{tgt_file.stem}_cloned.pdf"

    # Pass 1: Exact relative-path stem matches
    used_src: set[str] = set()
    used_tgt: set[str] = set()
    exact_rel_jobs: list[BatchJob] = []
    for rel_key in sorted(
        targets_by_rel_key.keys(),
        key=lambda k: targets_by_rel_key[k][1].as_posix().lower(),
    ):
        src_file = pdf_sources.get(rel_key) or bundle_sources.get(rel_key)
        if src_file is None:
            continue
        tgt_file, _tgt_rel = targets_by_rel_key[rel_key]
        sk = norm_path_key(src_file)
        tk = norm_path_key(tgt_file)
        if sk in used_src or tk in used_tgt:
            continue
        used_src.add(sk)
        used_tgt.add(tk)
        exact_rel_jobs.append(
            BatchJob(
                source_path=src_file,
                target_path=tgt_file,
                output_path=_out_path_for_target(tgt_file),
                mapping_mode=mapping_mode,
                offset=offset,
                ranges=ranges,
                pair_match_kind=PairMatchKind.EXACT,
                pair_confidence=1.0,
            )
        )

    # Pass 2: Multi-tier auto-pairing on remaining files
    rem_sources = [p for p in source_files if norm_path_key(p) not in used_src]
    rem_targets = [p for p in target_files if norm_path_key(p) not in used_tgt]
    extra_jobs = auto_pair_files(
        rem_sources,
        rem_targets,
        fuzzy_threshold=fuzzy_threshold,
        default_mapping_mode=mapping_mode,
        default_offset=offset,
        default_ranges=ranges,
    )
    for job in extra_jobs:
        if job.target_path is not None:
            job.output_path = _out_path_for_target(job.target_path)

    paired_jobs = exact_rel_jobs + extra_jobs
    paired_src_keys = {
        norm_path_key(j.source_path) for j in paired_jobs if j.source_path is not None
    }
    paired_tgt_keys = {
        norm_path_key(j.target_path) for j in paired_jobs if j.target_path is not None
    }
    unpaired_sources = [p for p in source_files if norm_path_key(p) not in paired_src_keys]
    unpaired_targets = [p for p in target_files if norm_path_key(p) not in paired_tgt_keys]

    return FolderPairScan(
        source_files=source_files,
        target_files=target_files,
        paired_jobs=paired_jobs,
        unpaired_sources=unpaired_sources,
        unpaired_targets=unpaired_targets,
    )


def discover_folder_pairs(
    source_dir: Path | str,
    target_dir: Path | str,
    output_dir: Path | str | None = None,
    *,
    recursive: bool = False,
    include_bundles: bool = True,
    mapping_mode: BatchMappingMode = BatchMappingMode.IDENTITY,
    offset: int = 0,
    ranges: str = "",
    fuzzy_threshold: float = 0.72,
) -> list[BatchJob]:
    """Pair source PDFs/bundles in ``source_dir`` with target PDFs in ``target_dir``."""
    return scan_folder_pair(
        source_dir,
        target_dir,
        output_dir,
        recursive=recursive,
        include_bundles=include_bundles,
        mapping_mode=mapping_mode,
        offset=offset,
        ranges=ranges,
        fuzzy_threshold=fuzzy_threshold,
    ).paired_jobs


def load_manifest(path: Path | str) -> list[BatchJob]:
    """Load a batch manifest JSON file (supports legacy list or ``{\"jobs\": [...]}``)."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    items = raw.get("jobs", []) if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise ValueError("Manifest JSON must be a list of job objects or contain a 'jobs' list.")
    return [BatchJob.from_manifest_dict(item) for item in items]


def save_manifest(jobs: list[BatchJob], path: Path | str) -> Path:
    """Save a list of ``BatchJob`` items to a JSON manifest file."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "jobs": [j.to_manifest_dict() for j in jobs],
    }
    p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return p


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
