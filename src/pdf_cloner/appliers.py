"""Apply outlines, page labels, links, annotations, and metadata to a target PDF."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pikepdf

from pdf_cloner.extractors import (
    build_page_objgen_map,
    expand_page_labels,
    extract_page_geometries,
    extract_page_labels,
)
from pdf_cloner.geometry import PageCoordTransformer, rect_iou
from pdf_cloner.models import (
    AlignmentMode,
    AnnotationRecord,
    DestinationSpec,
    LinkRecord,
    MergePolicy,
    MetadataRecord,
    OutlineNode,
    PageGeometry,
    PageLabelRule,
    PageMapping,
    Rect,
    TransferCategory,
    TransferOptions,
    TransferReport,
    UnmappedPolicy,
    VisualTransform,
)

_STRIP_FOR_FOREIGN_COPY = frozenset({"/P", "/Parent", "/Popup", "/IRT", "/StructParent", "/Dest"})


@dataclass
class TransformerCache:
    """Lazy cache of ``PageCoordTransformer`` per ``(src_idx, tgt_idx)``."""

    src_geoms: list[PageGeometry]
    tgt_geoms: list[PageGeometry]
    mapping: PageMapping
    mode: AlignmentMode
    _cache: dict[tuple[int, int], PageCoordTransformer] | None = None

    def get(self, src_idx: int, tgt_idx: int) -> PageCoordTransformer:
        if self._cache is None:
            self._cache = {}
        key = (src_idx, tgt_idx)
        if key not in self._cache:
            src_g = self.src_geoms[src_idx]
            tgt_g = self.tgt_geoms[tgt_idx]
            entry = self.mapping.get_entry(src_idx)
            vt: VisualTransform | None = entry.visual_transform if entry else None
            self._cache[key] = PageCoordTransformer(
                src_g, tgt_g, mode=self.mode, visual_transform=vt
            )
        return self._cache[key]


def _resolve_target_page(
    src_idx: int | None,
    mapping: PageMapping,
    unmapped_policy: UnmappedPolicy,
) -> tuple[int | None, bool]:
    """Return ``(target_page_idx, was_snapped)``."""
    if src_idx is None:
        return None, False
    direct = mapping.map_page(src_idx)
    if direct is not None:
        return direct, False
    if unmapped_policy == UnmappedPolicy.SNAP_NEAREST:
        snapped = mapping.nearest_mapped(src_idx)
        if snapped is not None:
            return snapped, True
    return None, False


def _transform_dest_to_pdf_array(
    dest: DestinationSpec,
    tgt_idx: int,
    tgt_pdf: pikepdf.Pdf,
    transformer: PageCoordTransformer | None,
) -> pikepdf.Array:
    """Build an explicit PDF destination array ``[page_ref, /FitType, ...]``."""
    page_ref = tgt_pdf.pages[tgt_idx].obj
    fit = dest.fit_type or "Fit"
    params = list(dest.params)

    if fit == "XYZ":
        left = params[0] if len(params) > 0 else None
        top = params[1] if len(params) > 1 else None
        zoom = params[2] if len(params) > 2 else None
        if transformer is not None and (left is not None or top is not None):
            sx = left if left is not None else transformer.src_geom.crop_box.x0
            sy = top if top is not None else transformer.src_geom.crop_box.y1
            tx, ty = transformer.transform_point(sx, sy)
            if left is not None:
                left = tx
            if top is not None:
                top = ty
        return pikepdf.Array([page_ref, pikepdf.Name("/XYZ"), left, top, zoom])

    if fit in {"FitH", "FitBH"}:
        top = params[0] if len(params) > 0 else None
        if transformer is not None and top is not None:
            _, top = transformer.transform_point(
                transformer.src_geom.crop_box.x0, top
            )
        return pikepdf.Array([page_ref, pikepdf.Name(f"/{fit}"), top])

    if fit in {"FitV", "FitBV"}:
        left = params[0] if len(params) > 0 else None
        if transformer is not None and left is not None:
            left, _ = transformer.transform_point(
                left, transformer.src_geom.crop_box.y0
            )
        return pikepdf.Array([page_ref, pikepdf.Name(f"/{fit}"), left])

    if fit == "FitR" and len(params) >= 4:
        r = Rect(
            params[0] if params[0] is not None else 0.0,
            params[1] if params[1] is not None else 0.0,
            params[2] if params[2] is not None else 0.0,
            params[3] if params[3] is not None else 0.0,
        )
        if transformer is not None:
            r = transformer.transform_rect(r)
        return pikepdf.Array(
            [page_ref, pikepdf.Name("/FitR"), r.x0, r.y0, r.x1, r.y1]
        )

    return pikepdf.Array([page_ref, pikepdf.Name(f"/{fit}")])


def _remap_destination(
    dest: DestinationSpec | None,
    mapping: PageMapping,
    tcache: TransformerCache,
    tgt_pdf: pikepdf.Pdf,
    unmapped_policy: UnmappedPolicy,
) -> tuple[pikepdf.Array | None, pikepdf.Dictionary | None, str]:
    """Remap ``DestinationSpec`` to ``(dest_array, action_dict, status)``.

    ``status`` is one of ``"ok"``, ``"snapped"``, ``"unmapped"``, ``"none"``.
    """
    if dest is None or dest.dest_type == "none":
        return None, None, "none"

    if dest.dest_type == "uri" and dest.uri:
        act = pikepdf.Dictionary(
            S=pikepdf.Name("/URI"),
            URI=pikepdf.String(dest.uri),
        )
        return None, act, "ok"

    if dest.dest_type == "goto":
        tgt_idx, snapped = _resolve_target_page(
            dest.page_index, mapping, unmapped_policy
        )
        if tgt_idx is None:
            return None, None, "unmapped"
        transformer = (
            tcache.get(dest.page_index, tgt_idx)
            if dest.page_index is not None
            else None
        )
        arr = _transform_dest_to_pdf_array(dest, tgt_idx, tgt_pdf, transformer)
        return arr, None, ("snapped" if snapped else "ok")

    return None, None, "none"


def _copy_value_to_pdf(target_pdf: pikepdf.Pdf, val: Any) -> Any:
    """Recursively copy a pikepdf value into ``target_pdf`` without mutating the source."""
    if isinstance(val, pikepdf.Object):
        if val.is_indirect:
            return target_pdf.copy_foreign(val)
        if isinstance(val, pikepdf.Dictionary):
            out = pikepdf.Dictionary()
            for k, v in val.items():
                out[k] = _copy_value_to_pdf(target_pdf, v)
            return out
        if isinstance(val, pikepdf.Array):
            return pikepdf.Array([_copy_value_to_pdf(target_pdf, item) for item in val])
    return val


def _safe_copy_annot(
    target_pdf: pikepdf.Pdf,
    src_annot: pikepdf.Dictionary,
    *,
    drop_ap: bool = False,
) -> pikepdf.Object:
    """Copy an annotation dictionary into ``target_pdf`` omitting page/parent/reply back-refs."""
    clean = pikepdf.Dictionary()
    for key, val in src_annot.items():
        ks = str(key)
        if ks in _STRIP_FOR_FOREIGN_COPY:
            continue
        if drop_ap and ks == "/AP":
            continue
        clean[key] = _copy_value_to_pdf(target_pdf, val)
    return target_pdf.make_indirect(clean)


# ---------------------------------------------------------------------------
# 1. Outline Applier
# ---------------------------------------------------------------------------


def _count_visible_descendants(node: OutlineNode) -> int:
    total = 0
    for child in node.children:
        total += 1
        if child.is_open and child.children:
            total += _count_visible_descendants(child)
    return total


def _filter_outline_nodes(
    nodes: list[OutlineNode],
    mapping: PageMapping,
    unmapped_policy: UnmappedPolicy,
    stats_obj: Any,
) -> list[OutlineNode]:
    """Filter/prepare outline nodes for DROP vs PRESERVE_UNLINKED/SNAP_NEAREST."""
    out: list[OutlineNode] = []
    for n in nodes:
        new_children = _filter_outline_nodes(
            n.children, mapping, unmapped_policy, stats_obj
        )
        is_unmapped_goto = (
            n.dest is not None
            and n.dest.dest_type == "goto"
            and n.dest.page_index is not None
            and mapping.map_page(n.dest.page_index) is None
        )
        if is_unmapped_goto and unmapped_policy == UnmappedPolicy.DROP:
            stats_obj.skipped_unmapped += 1
            out.extend(new_children)
            continue
        out.append(
            OutlineNode(
                title=n.title,
                dest=n.dest,
                color=n.color,
                flags=n.flags,
                is_open=n.is_open,
                children=new_children,
            )
        )
    return out


def _build_outline_items(
    nodes: list[OutlineNode],
    parent_ref: pikepdf.Object,
    tgt_pdf: pikepdf.Pdf,
    mapping: PageMapping,
    tcache: TransformerCache,
    unmapped_policy: UnmappedPolicy,
    stats_obj: Any,
    warnings: list[str],
) -> tuple[pikepdf.Object | None, pikepdf.Object | None, int]:
    """Build doubly-linked PDF outline items under ``parent_ref``.

    Returns ``(first_ref, last_ref, visible_count)``.
    """
    if not nodes:
        return None, None, 0

    built_refs: list[pikepdf.Object] = []
    visible_total = 0

    for node in nodes:
        item = pikepdf.Dictionary(
            Title=pikepdf.String(node.title),
            Parent=parent_ref,
        )
        if node.color:
            item["/C"] = pikepdf.Array([float(c) for c in node.color])
        if node.flags:
            item["/F"] = int(node.flags)

        dest_arr, act_dict, status = _remap_destination(
            node.dest, mapping, tcache, tgt_pdf, unmapped_policy
        )
        if dest_arr is not None:
            item["/Dest"] = dest_arr
        elif act_dict is not None:
            item["/A"] = act_dict

        if status == "unmapped":
            stats_obj.skipped_unmapped += 1
            warnings.append(
                f"Outline '{node.title}' points to unmapped source page "
                f"{(node.dest.page_index or 0) + 1}; preserved as unlinked."
            )
        elif status == "snapped":
            stats_obj.snapped_unmapped += 1

        item_ref = tgt_pdf.make_indirect(item)
        stats_obj.added += 1
        visible_total += 1

        if node.children:
            c_first, c_last, c_vis = _build_outline_items(
                node.children,
                item_ref,
                tgt_pdf,
                mapping,
                tcache,
                unmapped_policy,
                stats_obj,
                warnings,
            )
            if c_first is not None and c_last is not None:
                item_ref["/First"] = c_first
                item_ref["/Last"] = c_last
                item_ref["/Count"] = c_vis if node.is_open else -c_vis
                if node.is_open:
                    visible_total += c_vis

        built_refs.append(item_ref)

    for idx, ref in enumerate(built_refs):
        if idx > 0:
            ref["/Prev"] = built_refs[idx - 1]
        if idx + 1 < len(built_refs):
            ref["/Next"] = built_refs[idx + 1]

    return built_refs[0], built_refs[-1], visible_total


def apply_outline(
    tgt_pdf: pikepdf.Pdf,
    nodes: list[OutlineNode],
    mapping: PageMapping,
    tcache: TransformerCache,
    options: TransferOptions,
    report: TransferReport,
) -> None:
    """Apply outline nodes to ``tgt_pdf`` according to policy."""
    policy = options.policy_for(TransferCategory.OUTLINE)
    if policy == MergePolicy.SKIP or not nodes:
        return

    stats = report.stat_for(TransferCategory.OUTLINE)
    prepared = _filter_outline_nodes(nodes, mapping, options.unmapped_policy, stats)

    if options.dry_run:
        # Count what would be added without mutating tgt_pdf
        def _count(ns: list[OutlineNode]) -> int:
            return sum(1 + _count(n.children) for n in ns)

        stats.added += _count(prepared)
        return

    if not prepared:
        if policy == MergePolicy.REPLACE and "/Outlines" in tgt_pdf.Root:
            del tgt_pdf.Root["/Outlines"]
            stats.replaced += 1
        return

    existing_root = tgt_pdf.Root.get("/Outlines")
    if policy == MergePolicy.REPLACE or existing_root is None or "/First" not in existing_root:
        if existing_root is not None and policy == MergePolicy.REPLACE:
            stats.replaced += 1
        outline_root = tgt_pdf.make_indirect(
            pikepdf.Dictionary(Type=pikepdf.Name("/Outlines"))
        )
        first_ref, last_ref, vis_count = _build_outline_items(
            prepared,
            outline_root,
            tgt_pdf,
            mapping,
            tcache,
            options.unmapped_policy,
            stats,
            report.warnings,
        )
        if first_ref is not None and last_ref is not None:
            outline_root["/First"] = first_ref
            outline_root["/Last"] = last_ref
            outline_root["/Count"] = vis_count
            tgt_pdf.Root["/Outlines"] = outline_root
    else:
        # MERGE: append new top-level items after existing Last
        outline_root = existing_root
        first_ref, last_ref, vis_count = _build_outline_items(
            prepared,
            outline_root,
            tgt_pdf,
            mapping,
            tcache,
            options.unmapped_policy,
            stats,
            report.warnings,
        )
        if first_ref is not None and last_ref is not None:
            old_last = outline_root.get("/Last")
            if old_last is not None:
                old_last["/Next"] = first_ref
                first_ref["/Prev"] = old_last
            else:
                outline_root["/First"] = first_ref
            outline_root["/Last"] = last_ref
            old_count = int(outline_root.get("/Count", 0))
            outline_root["/Count"] = old_count + vis_count
            stats.merged_existing += 1


# ---------------------------------------------------------------------------
# 2. Page Labels Applier
# ---------------------------------------------------------------------------


def _expand_rules_to_tuples(
    rules: list[PageLabelRule], page_count: int
) -> list[tuple[str | None, str, int]]:
    """Expand rules into per-page ``(style, prefix, number)`` tuples."""
    if not rules:
        return [("D", "", i + 1) for i in range(page_count)]
    sorted_rules = sorted(rules, key=lambda r: r.start_page)
    out: list[tuple[str | None, str, int]] = []
    r_idx = 0
    active: PageLabelRule | None = None
    for p in range(page_count):
        while r_idx < len(sorted_rules) and sorted_rules[r_idx].start_page <= p:
            active = sorted_rules[r_idx]
            r_idx += 1
        if active is None:
            out.append(("D", "", p + 1))
        else:
            out.append((active.style, active.prefix, active.start_number + (p - active.start_page)))
    return out


def _compress_tuples_to_rules(
    tuples: list[tuple[str | None, str, int]]
) -> list[PageLabelRule]:
    """Compress per-page ``(style, prefix, number)`` tuples into minimal ``PageLabelRule`` list."""
    if not tuples:
        return []
    rules: list[PageLabelRule] = []
    cur_style, cur_prefix, cur_start_num = tuples[0]
    cur_start_page = 0
    for idx in range(1, len(tuples)):
        st, pref, num = tuples[idx]
        expected_num = cur_start_num + (idx - cur_start_page)
        same_style = st == cur_style and pref == cur_prefix
        same_seq = (st is None) or (num == expected_num)
        if not (same_style and same_seq):
            rules.append(
                PageLabelRule(
                    start_page=cur_start_page,
                    style=cur_style,
                    prefix=cur_prefix,
                    start_number=cur_start_num,
                )
            )
            cur_style, cur_prefix, cur_start_num = st, pref, num
            cur_start_page = idx

    rules.append(
        PageLabelRule(
            start_page=cur_start_page,
            style=cur_style,
            prefix=cur_prefix,
            start_number=cur_start_num,
        )
    )
    return rules


def preview_remapped_page_labels(
    src_rules: list[PageLabelRule],
    src_page_count: int,
    tgt_rules: list[PageLabelRule],
    tgt_page_count: int,
    mapping: PageMapping,
    policy: MergePolicy,
) -> list[PageLabelRule]:
    """Compute resulting ``PageLabelRule`` list for the target PDF."""
    if not src_rules or policy == MergePolicy.SKIP:
        return tgt_rules

    src_tuples = _expand_rules_to_tuples(src_rules, src_page_count)
    if policy == MergePolicy.REPLACE or not tgt_rules:
        tgt_tuples: list[tuple[str | None, str, int] | None] = [None] * tgt_page_count
    else:
        tgt_tuples = list(_expand_rules_to_tuples(tgt_rules, tgt_page_count))

    for entry in mapping.entries:
        if entry.target_page is None:
            continue
        if 0 <= entry.source_page < len(src_tuples) and 0 <= entry.target_page < tgt_page_count:
            if policy == MergePolicy.REPLACE or tgt_tuples[entry.target_page] is None:
                tgt_tuples[entry.target_page] = src_tuples[entry.source_page]

    # Fill any gaps in REPLACE mode with default decimal or unnumbered continuity
    filled: list[tuple[str | None, str, int]] = []
    for idx, item in enumerate(tgt_tuples):
        if item is not None:
            filled.append(item)
        else:
            filled.append(("D", "", idx + 1))
    return _compress_tuples_to_rules(filled)


def apply_page_labels(
    tgt_pdf: pikepdf.Pdf,
    src_rules: list[PageLabelRule],
    src_page_count: int,
    mapping: PageMapping,
    options: TransferOptions,
    report: TransferReport,
) -> None:
    """Apply remapped ``/PageLabels`` to ``tgt_pdf``."""
    policy = options.policy_for(TransferCategory.PAGE_LABELS)
    if policy == MergePolicy.SKIP or not src_rules:
        return

    stats = report.stat_for(TransferCategory.PAGE_LABELS)
    tgt_existing = extract_page_labels(tgt_pdf)
    new_rules = preview_remapped_page_labels(
        src_rules,
        src_page_count,
        tgt_existing,
        len(tgt_pdf.pages),
        mapping,
        policy,
    )
    stats.added += len(new_rules)
    if tgt_existing and policy == MergePolicy.REPLACE:
        stats.replaced += 1
    elif tgt_existing and policy == MergePolicy.MERGE:
        stats.merged_existing += 1

    if options.dry_run:
        return

    nums = pikepdf.Array()
    for rule in new_rules:
        d = pikepdf.Dictionary()
        if rule.style is not None:
            d["/S"] = pikepdf.Name(f"/{rule.style}")
        if rule.prefix:
            d["/P"] = pikepdf.String(rule.prefix)
        if rule.start_number != 1 or rule.style is not None:
            d["/St"] = int(rule.start_number)
        nums.append(int(rule.start_page))
        nums.append(d)

    tgt_pdf.Root["/PageLabels"] = pikepdf.Dictionary(Nums=nums)


# ---------------------------------------------------------------------------
# 3. Links Applier
# ---------------------------------------------------------------------------


def _build_semantic_link(
    rec: LinkRecord,
    new_rect: Rect,
    new_qp: list[float] | None,
    dest_arr: pikepdf.Array | None,
    act_dict: pikepdf.Dictionary | None,
    tgt_pdf: pikepdf.Pdf,
) -> pikepdf.Object:
    d = pikepdf.Dictionary(
        Type=pikepdf.Name("/Annot"),
        Subtype=pikepdf.Name("/Link"),
        Rect=pikepdf.Array(new_rect.as_list()),
    )
    if new_qp:
        d["/QuadPoints"] = pikepdf.Array(new_qp)
    if rec.border:
        d["/Border"] = pikepdf.Array(rec.border)
    else:
        d["/Border"] = pikepdf.Array([0, 0, 0])
    if rec.color:
        d["/C"] = pikepdf.Array(rec.color)
    if rec.highlight_mode:
        d["/H"] = pikepdf.Name(f"/{rec.highlight_mode}")
    if dest_arr is not None:
        d["/Dest"] = dest_arr
    elif act_dict is not None:
        d["/A"] = act_dict
    return tgt_pdf.make_indirect(d)


def apply_links(
    tgt_pdf: pikepdf.Pdf,
    links: list[LinkRecord],
    src_pdf: pikepdf.Pdf | None,
    mapping: PageMapping,
    tcache: TransformerCache,
    options: TransferOptions,
    report: TransferReport,
) -> None:
    """Apply remapped ``/Link`` annotations to ``tgt_pdf``."""
    policy = options.policy_for(TransferCategory.LINKS)
    if policy == MergePolicy.SKIP:
        return

    stats = report.stat_for(TransferCategory.LINKS)
    mapped_targets = {e.target_page for e in mapping.entries if e.target_page is not None}

    # Index source /Link objects by objgen for lossless cloning
    src_links_by_og: dict[tuple[int, int], pikepdf.Dictionary] = {}
    if src_pdf is not None:
        for page in src_pdf.pages:
            for annot in page.obj.get("/Annots", []):
                if isinstance(annot, pikepdf.Dictionary) and str(annot.get("/Subtype", "")) == "/Link":
                    if hasattr(annot, "objgen") and annot.objgen != (0, 0):
                        src_links_by_og[annot.objgen] = annot

    if not options.dry_run and policy == MergePolicy.REPLACE:
        for tgt_idx in mapped_targets:
            page = tgt_pdf.pages[tgt_idx]
            annots = page.obj.get("/Annots")
            if not annots:
                continue
            kept = [a for a in annots if str(a.get("/Subtype", "")) != "/Link"]
            removed = len(annots) - len(kept)
            if removed > 0:
                stats.replaced += removed
                if kept:
                    page.obj["/Annots"] = pikepdf.Array(kept)
                elif "/Annots" in page.obj:
                    del page.obj["/Annots"]

    # Gather existing target links for MERGE deduplication
    existing_links: dict[int, list[tuple[Rect, str | None]]] = {}
    for tgt_idx in mapped_targets:
        page = tgt_pdf.pages[tgt_idx]
        items: list[tuple[Rect, str | None]] = []
        if policy == MergePolicy.MERGE:
            for a in page.obj.get("/Annots", []):
                if isinstance(a, pikepdf.Dictionary) and str(a.get("/Subtype", "")) == "/Link":
                    r = Rect.from_list([float(x) for x in a.get("/Rect", [0, 0, 0, 0])]).normalized()
                    uri = None
                    if "/A" in a and isinstance(a["/A"], pikepdf.Dictionary) and "/URI" in a["/A"]:
                        uri = str(a["/A"]["/URI"])
                    items.append((r, uri))
        existing_links[tgt_idx] = items

    for rec in links:
        tgt_idx = mapping.map_page(rec.page_index)
        if tgt_idx is None:
            stats.skipped_unmapped += 1
            continue

        transformer = tcache.get(rec.page_index, tgt_idx)
        new_rect = transformer.transform_rect(rec.rect)
        new_qp = (
            transformer.transform_quadpoints(rec.quad_points)
            if rec.quad_points
            else None
        )

        dest_arr, act_dict, status = _remap_destination(
            rec.dest, mapping, tcache, tgt_pdf, options.unmapped_policy
        )
        if status == "unmapped":
            stats.skipped_unmapped += 1
            continue
        if status == "snapped":
            stats.snapped_unmapped += 1

        # Deduplicate in MERGE mode
        rec_uri = rec.dest.uri if rec.dest and rec.dest.dest_type == "uri" else None
        if policy == MergePolicy.MERGE:
            is_dup = False
            for ex_rect, ex_uri in existing_links.get(tgt_idx, []):
                if rect_iou(new_rect, ex_rect) >= options.dedupe_iou_threshold and ex_uri == rec_uri:
                    is_dup = True
                    break
            if is_dup:
                stats.skipped_duplicate += 1
                continue
            existing_links.setdefault(tgt_idx, []).append((new_rect, rec_uri))

        stats.added += 1
        if options.dry_run:
            continue

        page = tgt_pdf.pages[tgt_idx]
        src_obj = src_links_by_og.get(rec.source_objgen) if rec.source_objgen else None
        if src_obj is not None:
            new_link = _safe_copy_annot(tgt_pdf, src_obj, drop_ap=False)
            new_link["/Rect"] = pikepdf.Array(new_rect.as_list())
            if new_qp:
                new_link["/QuadPoints"] = pikepdf.Array(new_qp)
            if dest_arr is not None:
                new_link["/Dest"] = dest_arr
                if "/A" in new_link:
                    del new_link["/A"]
            elif act_dict is not None:
                new_link["/A"] = act_dict
                if "/Dest" in new_link:
                    del new_link["/Dest"]
        else:
            new_link = _build_semantic_link(
                rec, new_rect, new_qp, dest_arr, act_dict, tgt_pdf
            )

        new_link["/P"] = page.obj
        if "/Annots" not in page.obj:
            page.obj["/Annots"] = pikepdf.Array()
        page.obj["/Annots"].append(new_link)


# ---------------------------------------------------------------------------
# 4. Annotations Applier
# ---------------------------------------------------------------------------


def _build_semantic_annotation(
    rec: AnnotationRecord,
    new_rect: Rect,
    transformer: PageCoordTransformer,
    tgt_pdf: pikepdf.Pdf,
) -> pikepdf.Object:
    d = pikepdf.Dictionary(
        Type=pikepdf.Name("/Annot"),
        Subtype=pikepdf.Name(f"/{rec.subtype}"),
        Rect=pikepdf.Array(new_rect.as_list()),
    )
    if rec.contents:
        d["/Contents"] = pikepdf.String(rec.contents)
    if rec.author:
        d["/T"] = pikepdf.String(rec.author)
    if rec.subject:
        d["/Subj"] = pikepdf.String(rec.subject)
    if rec.nm:
        d["/NM"] = pikepdf.String(rec.nm)
    if rec.created:
        d["/CreationDate"] = pikepdf.String(rec.created)
    if rec.modified:
        d["/M"] = pikepdf.String(rec.modified)
    if rec.color:
        d["/C"] = pikepdf.Array(rec.color)
    if rec.interior_color:
        d["/IC"] = pikepdf.Array(rec.interior_color)
    if rec.opacity is not None:
        d["/CA"] = float(rec.opacity)
    if rec.flags:
        d["/F"] = int(rec.flags)
    if rec.quad_points:
        d["/QuadPoints"] = pikepdf.Array(transformer.transform_quadpoints(rec.quad_points))
    if rec.ink_list:
        d["/InkList"] = pikepdf.Array(
            [pikepdf.Array(transformer.transform_point_list(s)) for s in rec.ink_list]
        )
    if rec.vertices:
        d["/Vertices"] = pikepdf.Array(transformer.transform_point_list(rec.vertices))
    if rec.line_coords:
        d["/L"] = pikepdf.Array(transformer.transform_point_list(rec.line_coords))
    if rec.callout_line:
        d["/CL"] = pikepdf.Array(transformer.transform_point_list(rec.callout_line))
    if rec.icon_name:
        d["/Name"] = pikepdf.Name(f"/{rec.icon_name}")
    if rec.rich_text:
        d["/RC"] = pikepdf.String(rec.rich_text)
    if rec.border_width is not None:
        d["/BS"] = pikepdf.Dictionary(W=float(rec.border_width))
    return tgt_pdf.make_indirect(d)


def apply_annotations(
    tgt_pdf: pikepdf.Pdf,
    annotations: list[AnnotationRecord],
    src_pdf: pikepdf.Pdf | None,
    mapping: PageMapping,
    tcache: TransformerCache,
    options: TransferOptions,
    report: TransferReport,
) -> None:
    """Apply markup/comment annotations (losslessly when ``src_pdf`` is provided)."""
    policy = options.policy_for(TransferCategory.ANNOTATIONS)
    if policy == MergePolicy.SKIP:
        return

    stats = report.stat_for(TransferCategory.ANNOTATIONS)
    mapped_targets = {e.target_page for e in mapping.entries if e.target_page is not None}

    # Index source annotations by objgen for lossless cloning
    src_annots_by_og: dict[tuple[int, int], pikepdf.Dictionary] = {}
    if src_pdf is not None:
        for page in src_pdf.pages:
            for annot in page.obj.get("/Annots", []):
                if not isinstance(annot, pikepdf.Dictionary):
                    continue
                st = str(annot.get("/Subtype", "")).lstrip("/")
                if st in {"Link", "Widget", "Popup"}:
                    continue
                if hasattr(annot, "objgen") and annot.objgen != (0, 0):
                    src_annots_by_og[annot.objgen] = annot

    if not options.dry_run and policy == MergePolicy.REPLACE:
        for tgt_idx in mapped_targets:
            page = tgt_pdf.pages[tgt_idx]
            annots = page.obj.get("/Annots")
            if not annots:
                continue
            kept = [
                a
                for a in annots
                if str(a.get("/Subtype", "")).lstrip("/") in {"Link", "Widget"}
            ]
            removed = len(annots) - len(kept)
            if removed > 0:
                stats.replaced += removed
                if kept:
                    page.obj["/Annots"] = pikepdf.Array(kept)
                elif "/Annots" in page.obj:
                    del page.obj["/Annots"]

    # Existing annotations for MERGE deduplication
    existing_nms: set[str] = set()
    existing_geom: dict[int, list[tuple[str, str, Rect]]] = {}
    if policy == MergePolicy.MERGE:
        for tgt_idx in mapped_targets:
            page = tgt_pdf.pages[tgt_idx]
            page_items: list[tuple[str, str, Rect]] = []
            for a in page.obj.get("/Annots", []):
                if not isinstance(a, pikepdf.Dictionary):
                    continue
                st = str(a.get("/Subtype", "")).lstrip("/")
                if st in {"Link", "Widget", "Popup"}:
                    continue
                if "/NM" in a:
                    existing_nms.add(str(a["/NM"]))
                r = Rect.from_list([float(x) for x in a.get("/Rect", [0, 0, 0, 0])]).normalized()
                page_items.append((st, str(a.get("/Contents", "")), r))
            existing_geom[tgt_idx] = page_items

    # Pass 1: clone/create annotations and record mapping for /IRT reply reconnection
    cloned_by_nm: dict[str, pikepdf.Object] = {}
    cloned_by_og: dict[tuple[int, int], pikepdf.Object] = {}
    pending_irt: list[tuple[pikepdf.Object, AnnotationRecord]] = []

    for rec in annotations:
        tgt_idx = mapping.map_page(rec.page_index)
        if tgt_idx is None:
            stats.skipped_unmapped += 1
            continue

        transformer = tcache.get(rec.page_index, tgt_idx)
        new_rect = transformer.transform_rect(rec.rect)

        if policy == MergePolicy.MERGE:
            if rec.nm and rec.nm in existing_nms:
                stats.skipped_duplicate += 1
                continue
            is_dup = False
            for ex_st, ex_contents, ex_rect in existing_geom.get(tgt_idx, []):
                if (
                    ex_st == rec.subtype
                    and ex_contents == rec.contents
                    and rect_iou(new_rect, ex_rect) >= options.dedupe_iou_threshold
                ):
                    is_dup = True
                    break
            if is_dup:
                stats.skipped_duplicate += 1
                continue
            if rec.nm:
                existing_nms.add(rec.nm)
            existing_geom.setdefault(tgt_idx, []).append((rec.subtype, rec.contents, new_rect))

        stats.added += 1
        if options.dry_run:
            continue

        page = tgt_pdf.pages[tgt_idx]
        src_obj = src_annots_by_og.get(rec.source_objgen) if rec.source_objgen else None
        rot_changed = (
            transformer.src_geom.rotation % 360 != transformer.tgt_geom.rotation % 360
        )

        if src_obj is not None:
            # Drop /AP if rotation changed so PDF viewers regenerate right-side-up appearance
            new_annot = _safe_copy_annot(tgt_pdf, src_obj, drop_ap=rot_changed)
            new_annot["/Rect"] = pikepdf.Array(new_rect.as_list())
            if "/QuadPoints" in new_annot and rec.quad_points:
                new_annot["/QuadPoints"] = pikepdf.Array(
                    transformer.transform_quadpoints(rec.quad_points)
                )
            if "/InkList" in new_annot and rec.ink_list:
                new_annot["/InkList"] = pikepdf.Array(
                    [
                        pikepdf.Array(transformer.transform_point_list(s))
                        for s in rec.ink_list
                    ]
                )
            if "/Vertices" in new_annot and rec.vertices:
                new_annot["/Vertices"] = pikepdf.Array(
                    transformer.transform_point_list(rec.vertices)
                )
            if "/L" in new_annot and rec.line_coords:
                new_annot["/L"] = pikepdf.Array(
                    transformer.transform_point_list(rec.line_coords)
                )
            if "/CL" in new_annot and rec.callout_line:
                new_annot["/CL"] = pikepdf.Array(
                    transformer.transform_point_list(rec.callout_line)
                )

            # Clone linked /Popup if present
            if "/Popup" in src_obj and isinstance(src_obj["/Popup"], pikepdf.Dictionary):
                pop_src = src_obj["/Popup"]
                pop_new = _safe_copy_annot(tgt_pdf, pop_src, drop_ap=False)
                if rec.popup_rect is not None:
                    pop_new["/Rect"] = pikepdf.Array(
                        transformer.transform_rect(rec.popup_rect).as_list()
                    )
                pop_new["/Parent"] = new_annot
                pop_new["/P"] = page.obj
                new_annot["/Popup"] = pop_new
                if "/Annots" not in page.obj:
                    page.obj["/Annots"] = pikepdf.Array()
                page.obj["/Annots"].append(pop_new)
        else:
            new_annot = _build_semantic_annotation(rec, new_rect, transformer, tgt_pdf)
            if rec.popup_rect is not None:
                pop_rect = transformer.transform_rect(rec.popup_rect)
                pop_new = tgt_pdf.make_indirect(
                    pikepdf.Dictionary(
                        Type=pikepdf.Name("/Annot"),
                        Subtype=pikepdf.Name("/Popup"),
                        Rect=pikepdf.Array(pop_rect.as_list()),
                        Open=bool(rec.popup_open),
                        Parent=new_annot,
                        P=page.obj,
                    )
                )
                new_annot["/Popup"] = pop_new
                if "/Annots" not in page.obj:
                    page.obj["/Annots"] = pikepdf.Array()
                page.obj["/Annots"].append(pop_new)

        new_annot["/P"] = page.obj
        if "/Annots" not in page.obj:
            page.obj["/Annots"] = pikepdf.Array()
        page.obj["/Annots"].append(new_annot)

        if rec.nm:
            cloned_by_nm[rec.nm] = new_annot
        if rec.source_objgen:
            cloned_by_og[rec.source_objgen] = new_annot
        if rec.irt_nm or rec.irt_objgen:
            pending_irt.append((new_annot, rec))

    # Pass 2: reconnect /IRT reply threads
    if not options.dry_run:
        for child_annot, rec in pending_irt:
            parent_ref = None
            if rec.irt_objgen and rec.irt_objgen in cloned_by_og:
                parent_ref = cloned_by_og[rec.irt_objgen]
            elif rec.irt_nm and rec.irt_nm in cloned_by_nm:
                parent_ref = cloned_by_nm[rec.irt_nm]
            if parent_ref is not None:
                child_annot["/IRT"] = parent_ref


# ---------------------------------------------------------------------------
# 5. Metadata & Viewer Settings Applier
# ---------------------------------------------------------------------------


def apply_metadata(
    tgt_pdf: pikepdf.Pdf,
    metadata: MetadataRecord | None,
    mapping: PageMapping,
    tcache: TransformerCache,
    options: TransferOptions,
    report: TransferReport,
) -> None:
    """Apply DocInfo, viewer preferences, and named destinations."""
    policy = options.policy_for(TransferCategory.METADATA)
    if policy == MergePolicy.SKIP or metadata is None:
        return

    stats = report.stat_for(TransferCategory.METADATA)
    if options.dry_run:
        stats.added += len(metadata.docinfo) + len(metadata.named_destinations)
        return

    with tgt_pdf.open_metadata(set_pikepdf_as_editor=False) as _:
        pass
    for k, v in metadata.docinfo.items():
        pdf_key = f"/{k}"
        if policy == MergePolicy.REPLACE or pdf_key not in tgt_pdf.docinfo:
            tgt_pdf.docinfo[pdf_key] = pikepdf.String(v)
            stats.added += 1

    if metadata.page_layout and (
        policy == MergePolicy.REPLACE or "/PageLayout" not in tgt_pdf.Root
    ):
        tgt_pdf.Root["/PageLayout"] = pikepdf.Name(f"/{metadata.page_layout}")
        stats.added += 1

    if metadata.page_mode and (
        policy == MergePolicy.REPLACE or "/PageMode" not in tgt_pdf.Root
    ):
        tgt_pdf.Root["/PageMode"] = pikepdf.Name(f"/{metadata.page_mode}")
        stats.added += 1

    if metadata.viewer_preferences:
        vp = tgt_pdf.Root.get("/ViewerPreferences")
        if vp is None or policy == MergePolicy.REPLACE:
            vp = pikepdf.Dictionary()
        for k, v in metadata.viewer_preferences.items():
            if isinstance(v, bool):
                vp[f"/{k}"] = v
            elif isinstance(v, (int, float)):
                vp[f"/{k}"] = v
            elif isinstance(v, str):
                vp[f"/{k}"] = pikepdf.Name(f"/{v}")
        tgt_pdf.Root["/ViewerPreferences"] = vp

    if metadata.named_destinations:
        names_dict = tgt_pdf.Root.get("/Names")
        if names_dict is None:
            names_dict = pikepdf.Dictionary()
            tgt_pdf.Root["/Names"] = names_dict
        pairs: list[tuple[str, pikepdf.Array]] = []
        for name, spec in sorted(metadata.named_destinations.items()):
            arr, _, status = _remap_destination(
                spec, mapping, tcache, tgt_pdf, options.unmapped_policy
            )
            if arr is not None:
                pairs.append((name, arr))
                stats.added += 1
            elif status == "unmapped":
                stats.skipped_unmapped += 1

        if pairs:
            flat = pikepdf.Array()
            for n, a in pairs:
                flat.append(pikepdf.String(n))
                flat.append(a)
            names_dict["/Dests"] = pikepdf.Dictionary(Names=flat)


def make_transformer_cache(
    src_geoms: list[PageGeometry],
    tgt_pdf: pikepdf.Pdf,
    mapping: PageMapping,
    mode: AlignmentMode,
) -> TransformerCache:
    """Create a ``TransformerCache`` for applying to ``tgt_pdf``."""
    tgt_geoms = extract_page_geometries(tgt_pdf)
    return TransformerCache(
        src_geoms=src_geoms,
        tgt_geoms=tgt_geoms,
        mapping=mapping,
        mode=mode,
    )
