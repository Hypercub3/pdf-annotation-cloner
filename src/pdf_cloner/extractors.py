"""Extract page geometries, outlines, page labels, links, annotations, and metadata."""

from __future__ import annotations

from typing import Any

import pikepdf

from pdf_cloner.models import (
    AnnotationRecord,
    DestinationSpec,
    LinkRecord,
    MetadataRecord,
    OutlineNode,
    PageGeometry,
    PageLabelRule,
    Rect,
)


def _as_float_list(obj: Any) -> list[float]:
    if obj is None:
        return []
    return [float(x) for x in obj]


def _as_opt_float(obj: Any) -> float | None:
    if obj is None or isinstance(obj, pikepdf.Object) and str(obj) == "null":
        return None
    try:
        return float(obj)
    except (TypeError, ValueError):
        return None


def _get_inherited_attr(page_obj: pikepdf.Object, key: str) -> Any:
    """Walk ``/Parent`` chain to resolve inherited PDF page attributes (``/CropBox``, ``/MediaBox``, ``/Rotate``)."""
    cur: Any = page_obj
    seen: set[tuple[int, int]] = set()
    while cur is not None:
        if hasattr(cur, "objgen"):
            og = cur.objgen
            if og in seen and og != (0, 0):
                break
            seen.add(og)
        if key in cur:
            return cur[key]
        cur = cur.get("/Parent")
    return None


def build_page_objgen_map(pdf: pikepdf.Pdf) -> dict[tuple[int, int], int]:
    """Map each page's ``objgen`` to its 0-based page index."""
    return {page.obj.objgen: idx for idx, page in enumerate(pdf.pages)}


def extract_page_geometries(pdf: pikepdf.Pdf) -> list[PageGeometry]:
    """Extract normalized ``PageGeometry`` for every page in ``pdf``."""
    geoms: list[PageGeometry] = []
    for idx, page in enumerate(pdf.pages):
        mb_raw = _get_inherited_attr(page.obj, "/MediaBox")
        cb_raw = _get_inherited_attr(page.obj, "/CropBox") or mb_raw
        rot_raw = _get_inherited_attr(page.obj, "/Rotate")
        uu_raw = page.obj.get("/UserUnit")

        mb = Rect.from_list(_as_float_list(mb_raw)) if mb_raw else Rect(0, 0, 612, 792)
        cb = Rect.from_list(_as_float_list(cb_raw)) if cb_raw else mb
        rot = int(rot_raw) % 360 if rot_raw is not None else 0
        uu = float(uu_raw) if uu_raw is not None else 1.0
        geoms.append(
            PageGeometry(
                page_index=idx,
                media_box=mb.normalized(),
                crop_box=cb.normalized(),
                rotation=rot,
                user_unit=uu,
            )
        )
    return geoms


def _parse_explicit_dest_array(
    arr: pikepdf.Array, page_map: dict[tuple[int, int], int]
) -> DestinationSpec:
    if len(arr) == 0:
        return DestinationSpec(dest_type="none")
    page_ref = arr[0]
    page_idx: int | None = None
    if isinstance(page_ref, pikepdf.Object) and hasattr(page_ref, "objgen"):
        page_idx = page_map.get(page_ref.objgen)
    elif isinstance(page_ref, int):
        page_idx = int(page_ref)

    fit_type = str(arr[1]).lstrip("/") if len(arr) > 1 else "Fit"
    params = [_as_opt_float(arr[i]) for i in range(2, len(arr))]
    return DestinationSpec(
        dest_type="goto",
        page_index=page_idx,
        fit_type=fit_type,
        params=params,
    )


def _walk_name_tree(node: pikepdf.Object, out: dict[str, Any], visited: set[tuple[int, int]]) -> None:
    if hasattr(node, "objgen"):
        og = node.objgen
        if og in visited and og != (0, 0):
            return
        visited.add(og)

    if "/Names" in node:
        names_arr = node["/Names"]
        for i in range(0, len(names_arr) - 1, 2):
            key = str(names_arr[i])
            out[key] = names_arr[i + 1]
    if "/Kids" in node:
        for kid in node["/Kids"]:
            _walk_name_tree(kid, out, visited)


def extract_named_destinations(
    pdf: pikepdf.Pdf, page_map: dict[tuple[int, int], int]
) -> dict[str, DestinationSpec]:
    """Extract PDF 1.1 ``/Root/Dests`` and PDF 1.2+ ``/Root/Names/Dests``."""
    result: dict[str, DestinationSpec] = {}
    root = pdf.Root

    if "/Dests" in root and isinstance(root["/Dests"], pikepdf.Dictionary):
        for k, v in root["/Dests"].items():
            name = str(k).lstrip("/")
            if isinstance(v, pikepdf.Dictionary) and "/D" in v:
                v = v["/D"]
            if isinstance(v, pikepdf.Array):
                result[name] = _parse_explicit_dest_array(v, page_map)

    if "/Names" in root and "/Dests" in root["/Names"]:
        raw_map: dict[str, Any] = {}
        _walk_name_tree(root["/Names"]["/Dests"], raw_map, set())
        for name, v in raw_map.items():
            if isinstance(v, pikepdf.Dictionary) and "/D" in v:
                v = v["/D"]
            if isinstance(v, pikepdf.Array):
                result[name] = _parse_explicit_dest_array(v, page_map)

    return result


def resolve_destination(
    raw_dest: Any,
    raw_action: Any,
    page_map: dict[tuple[int, int], int],
    named_dests: dict[str, DestinationSpec],
) -> DestinationSpec | None:
    """Resolve a ``/Dest`` or ``/A`` object into a normalized ``DestinationSpec``."""
    if raw_dest is not None:
        if isinstance(raw_dest, pikepdf.Array):
            return _parse_explicit_dest_array(raw_dest, page_map)
        if isinstance(raw_dest, (pikepdf.Name, pikepdf.String, str)):
            key = str(raw_dest).lstrip("/") if isinstance(raw_dest, pikepdf.Name) else str(raw_dest)
            if key in named_dests:
                resolved = named_dests[key]
                return DestinationSpec(
                    dest_type="goto",
                    page_index=resolved.page_index,
                    fit_type=resolved.fit_type,
                    params=list(resolved.params),
                    named_dest=key,
                )
            return DestinationSpec(dest_type="named", named_dest=key)

    if raw_action is not None and isinstance(raw_action, pikepdf.Dictionary):
        action_type = str(raw_action.get("/S", "")).lstrip("/")
        if action_type == "GoTo" and "/D" in raw_action:
            return resolve_destination(raw_action["/D"], None, page_map, named_dests)
        if action_type == "URI" and "/URI" in raw_action:
            return DestinationSpec(
                dest_type="uri",
                uri=str(raw_action["/URI"]),
                raw_action_type="URI",
            )
        if action_type:
            return DestinationSpec(dest_type="other", raw_action_type=action_type)

    return None


def _extract_outline_siblings(
    first_item: pikepdf.Object | None,
    page_map: dict[tuple[int, int], int],
    named_dests: dict[str, DestinationSpec],
    visited: set[tuple[int, int]],
) -> list[OutlineNode]:
    nodes: list[OutlineNode] = []
    cur = first_item
    while cur is not None:
        og = cur.objgen if hasattr(cur, "objgen") else None
        if og is not None and og != (0, 0):
            if og in visited:
                break
            visited.add(og)

        title = str(cur.get("/Title", ""))
        dest = resolve_destination(cur.get("/Dest"), cur.get("/A"), page_map, named_dests)
        color = _as_float_list(cur.get("/C")) if "/C" in cur else None
        flags = int(cur.get("/F", 0))
        count_val = int(cur.get("/Count", 0))
        is_open = count_val >= 0

        children: list[OutlineNode] = []
        if "/First" in cur:
            children = _extract_outline_siblings(
                cur["/First"], page_map, named_dests, visited
            )

        nodes.append(
            OutlineNode(
                title=title,
                dest=dest,
                color=color,
                flags=flags,
                is_open=is_open,
                children=children,
            )
        )
        cur = cur.get("/Next")
    return nodes


def extract_outline(
    pdf: pikepdf.Pdf,
    page_map: dict[tuple[int, int], int],
    named_dests: dict[str, DestinationSpec],
) -> list[OutlineNode]:
    """Extract the full bookmark hierarchy from ``/Root/Outlines``."""
    outlines = pdf.Root.get("/Outlines")
    if outlines is None or "/First" not in outlines:
        return []
    return _extract_outline_siblings(outlines["/First"], page_map, named_dests, set())


def extract_page_labels(pdf: pikepdf.Pdf) -> list[PageLabelRule]:
    """Extract ``/Root/PageLabels`` range rules."""
    pl = pdf.Root.get("/PageLabels")
    if pl is None or "/Nums" not in pl:
        return []
    nums = pl["/Nums"]
    rules: list[PageLabelRule] = []
    for i in range(0, len(nums) - 1, 2):
        start_page = int(nums[i])
        spec = nums[i + 1]
        style: str | None = None
        prefix = ""
        start_number = 1
        if isinstance(spec, pikepdf.Dictionary):
            if "/S" in spec:
                style = str(spec["/S"]).lstrip("/")
            if "/P" in spec:
                prefix = str(spec["/P"])
            if "/St" in spec:
                start_number = int(spec["/St"])
        rules.append(
            PageLabelRule(
                start_page=start_page,
                style=style,
                prefix=prefix,
                start_number=start_number,
            )
        )
    rules.sort(key=lambda r: r.start_page)
    return rules


def _to_roman(n: int, upper: bool = True) -> str:
    if n <= 0:
        return str(n)
    table = [
        (1000, "M"), (900, "CM"), (500, "D"), (400, "CD"),
        (100, "C"), (90, "XC"), (50, "L"), (40, "XL"),
        (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"),
    ]
    parts: list[str] = []
    rem = n
    for val, sym in table:
        while rem >= val:
            parts.append(sym)
            rem -= val
    res = "".join(parts)
    return res if upper else res.lower()


def _to_alpha(n: int, upper: bool = True) -> str:
    if n <= 0:
        return str(n)
    # PDF spec: 1->A, 26->Z, 27->AA, 28->BB ...
    idx = (n - 1) % 26
    rep = ((n - 1) // 26) + 1
    ch = chr((ord("A") if upper else ord("a")) + idx)
    return ch * rep


def format_page_label(style: str | None, prefix: str, number: int) -> str:
    """Format a single PDF page label per ISO 32000-1 Table 159."""
    if style == "D":
        num_str = str(number)
    elif style == "R":
        num_str = _to_roman(number, upper=True)
    elif style == "r":
        num_str = _to_roman(number, upper=False)
    elif style == "A":
        num_str = _to_alpha(number, upper=True)
    elif style == "a":
        num_str = _to_alpha(number, upper=False)
    else:
        num_str = ""
    return f"{prefix}{num_str}"


def expand_page_labels(rules: list[PageLabelRule], page_count: int) -> list[str]:
    """Expand ``PageLabelRule`` list to one formatted string per page (0..page_count-1)."""
    if page_count <= 0:
        return []
    if not rules:
        return [str(i + 1) for i in range(page_count)]

    sorted_rules = sorted(rules, key=lambda r: r.start_page)
    labels: list[str] = []
    rule_idx = 0
    active: PageLabelRule | None = None
    for p in range(page_count):
        while rule_idx < len(sorted_rules) and sorted_rules[rule_idx].start_page <= p:
            active = sorted_rules[rule_idx]
            rule_idx += 1
        if active is None:
            labels.append(str(p + 1))
        else:
            num = active.start_number + (p - active.start_page)
            labels.append(format_page_label(active.style, active.prefix, num))
    return labels


def extract_links(
    pdf: pikepdf.Pdf,
    page_map: dict[tuple[int, int], int],
    named_dests: dict[str, DestinationSpec],
) -> list[LinkRecord]:
    """Extract all ``/Link`` annotations from all pages."""
    links: list[LinkRecord] = []
    for page_idx, page in enumerate(pdf.pages):
        annots = page.obj.get("/Annots")
        if not annots:
            continue
        for annot in annots:
            if not isinstance(annot, pikepdf.Dictionary):
                continue
            if str(annot.get("/Subtype", "")) != "/Link":
                continue
            rect_raw = annot.get("/Rect")
            if not rect_raw:
                continue
            rect = Rect.from_list(_as_float_list(rect_raw)).normalized()
            dest = resolve_destination(annot.get("/Dest"), annot.get("/A"), page_map, named_dests)
            qp = _as_float_list(annot.get("/QuadPoints")) if "/QuadPoints" in annot else None
            border = _as_float_list(annot.get("/Border")) if "/Border" in annot else None
            color = _as_float_list(annot.get("/C")) if "/C" in annot else None
            hm = str(annot["/H"]).lstrip("/") if "/H" in annot else None
            og = annot.objgen if hasattr(annot, "objgen") and annot.objgen != (0, 0) else None
            links.append(
                LinkRecord(
                    page_index=page_idx,
                    rect=rect,
                    dest=dest,
                    quad_points=qp,
                    border=border,
                    color=color,
                    highlight_mode=hm,
                    source_objgen=og,
                )
            )
    return links


def extract_annotations(pdf: pikepdf.Pdf) -> list[AnnotationRecord]:
    """Extract all markup/comment annotations (excluding ``/Link``, ``/Widget``, standalone ``/Popup``)."""
    records: list[AnnotationRecord] = []
    for page_idx, page in enumerate(pdf.pages):
        annots = page.obj.get("/Annots")
        if not annots:
            continue
        for annot in annots:
            if not isinstance(annot, pikepdf.Dictionary):
                continue
            subtype = str(annot.get("/Subtype", "")).lstrip("/")
            if not subtype or subtype in {"Link", "Widget", "Popup"}:
                continue
            rect_raw = annot.get("/Rect")
            if not rect_raw:
                continue
            rect = Rect.from_list(_as_float_list(rect_raw)).normalized()

            ink_list: list[list[float]] | None = None
            if "/InkList" in annot:
                ink_list = [_as_float_list(stroke) for stroke in annot["/InkList"]]

            irt_nm: str | None = None
            irt_objgen: tuple[int, int] | None = None
            if "/IRT" in annot:
                irt = annot["/IRT"]
                if isinstance(irt, pikepdf.Dictionary):
                    if "/NM" in irt:
                        irt_nm = str(irt["/NM"])
                    if hasattr(irt, "objgen") and irt.objgen != (0, 0):
                        irt_objgen = irt.objgen

            popup_rect: Rect | None = None
            popup_open = False
            if "/Popup" in annot and isinstance(annot["/Popup"], pikepdf.Dictionary):
                pop = annot["/Popup"]
                if "/Rect" in pop:
                    popup_rect = Rect.from_list(_as_float_list(pop["/Rect"])).normalized()
                popup_open = bool(pop.get("/Open", False))

            border_width: float | None = None
            if "/BS" in annot and isinstance(annot["/BS"], pikepdf.Dictionary) and "/W" in annot["/BS"]:
                border_width = float(annot["/BS"]["/W"])

            og = annot.objgen if hasattr(annot, "objgen") and annot.objgen != (0, 0) else None

            records.append(
                AnnotationRecord(
                    page_index=page_idx,
                    subtype=subtype,
                    rect=rect,
                    contents=str(annot.get("/Contents", "")),
                    author=str(annot.get("/T", "")),
                    subject=str(annot.get("/Subj", "")),
                    nm=str(annot["/NM"]) if "/NM" in annot else None,
                    created=str(annot["/CreationDate"]) if "/CreationDate" in annot else None,
                    modified=str(annot["/M"]) if "/M" in annot else None,
                    color=_as_float_list(annot.get("/C")) if "/C" in annot else None,
                    interior_color=_as_float_list(annot.get("/IC")) if "/IC" in annot else None,
                    opacity=float(annot["/CA"]) if "/CA" in annot else None,
                    flags=int(annot.get("/F", 0)),
                    quad_points=(
                        _as_float_list(annot.get("/QuadPoints"))
                        if "/QuadPoints" in annot
                        else None
                    ),
                    ink_list=ink_list,
                    vertices=(
                        _as_float_list(annot.get("/Vertices"))
                        if "/Vertices" in annot
                        else None
                    ),
                    line_coords=(
                        _as_float_list(annot.get("/L")) if "/L" in annot else None
                    ),
                    callout_line=(
                        _as_float_list(annot.get("/CL")) if "/CL" in annot else None
                    ),
                    icon_name=str(annot["/Name"]).lstrip("/") if "/Name" in annot else None,
                    irt_nm=irt_nm,
                    irt_objgen=irt_objgen,
                    popup_rect=popup_rect,
                    popup_open=popup_open,
                    rich_text=str(annot["/RC"]) if "/RC" in annot else None,
                    border_width=border_width,
                    source_objgen=og,
                )
            )
    return records


def extract_metadata(
    pdf: pikepdf.Pdf,
    page_map: dict[tuple[int, int], int],
    named_dests: dict[str, DestinationSpec],
) -> MetadataRecord:
    """Extract DocInfo, viewer preferences, page layout/mode, and named destinations."""
    docinfo: dict[str, str] = {}
    if pdf.docinfo:
        for key in ("/Title", "/Author", "/Subject", "/Keywords", "/Creator"):
            if key in pdf.docinfo:
                docinfo[key.lstrip("/")] = str(pdf.docinfo[key])

    root = pdf.Root
    page_layout = str(root["/PageLayout"]).lstrip("/") if "/PageLayout" in root else None
    page_mode = str(root["/PageMode"]).lstrip("/") if "/PageMode" in root else None

    viewer_prefs: dict[str, Any] = {}
    if "/ViewerPreferences" in root and isinstance(root["/ViewerPreferences"], pikepdf.Dictionary):
        for k, v in root["/ViewerPreferences"].items():
            key_name = str(k).lstrip("/")
            if isinstance(v, pikepdf.Name):
                viewer_prefs[key_name] = str(v).lstrip("/")
            elif isinstance(v, (bool, int, float)):
                viewer_prefs[key_name] = v
            elif isinstance(v, pikepdf.String):
                viewer_prefs[key_name] = str(v)

    return MetadataRecord(
        docinfo=docinfo,
        page_layout=page_layout,
        page_mode=page_mode,
        viewer_preferences=viewer_prefs,
        named_destinations=named_dests,
    )
