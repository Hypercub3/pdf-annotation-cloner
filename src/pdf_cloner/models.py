"""Core data models for PDF Annotation Cloner."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class TransferCategory(str, Enum):
    """Transferable PDF customization categories."""

    OUTLINE = "outline"
    LINKS = "links"
    PAGE_LABELS = "page_labels"
    ANNOTATIONS = "annotations"
    METADATA = "metadata"


class MergePolicy(str, Enum):
    """How source customizations interact with existing target customizations."""

    REPLACE = "replace"
    MERGE = "merge"
    SKIP = "skip"


class AlignmentMode(str, Enum):
    """Coordinate transformation strategy between source and target pages."""

    EXACT = "exact"
    PAGE_BOX = "page_box"
    CONTENT_AWARE = "content_aware"


class UnmappedPolicy(str, Enum):
    """How to handle items referencing unmapped source pages."""

    PRESERVE_UNLINKED = "preserve_unlinked"
    SNAP_NEAREST = "snap_nearest"
    DROP = "drop"


@dataclass
class Rect:
    """Axis-aligned rectangle in PDF user-space coordinates."""

    x0: float
    y0: float
    x1: float
    y1: float

    def normalized(self) -> Rect:
        """Return a copy with ``x0 <= x1`` and ``y0 <= y1``."""
        return Rect(
            min(self.x0, self.x1),
            min(self.y0, self.y1),
            max(self.x0, self.x1),
            max(self.y0, self.y1),
        )

    @property
    def width(self) -> float:
        return abs(self.x1 - self.x0)

    @property
    def height(self) -> float:
        return abs(self.y1 - self.y0)

    def as_list(self) -> list[float]:
        return [self.x0, self.y0, self.x1, self.y1]

    @classmethod
    def from_list(cls, vals: list[float] | tuple[float, ...]) -> Rect:
        return cls(float(vals[0]), float(vals[1]), float(vals[2]), float(vals[3]))

    def to_dict(self) -> dict[str, float]:
        return {"x0": self.x0, "y0": self.y0, "x1": self.x1, "y1": self.y1}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Rect:
        return cls(
            float(data["x0"]),
            float(data["y0"]),
            float(data["x1"]),
            float(data["y1"]),
        )


@dataclass
class PageGeometry:
    """Geometry metadata for a single PDF page (0-based index)."""

    page_index: int
    media_box: Rect
    crop_box: Rect
    rotation: int = 0
    user_unit: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_index": self.page_index,
            "media_box": self.media_box.to_dict(),
            "crop_box": self.crop_box.to_dict(),
            "rotation": self.rotation,
            "user_unit": self.user_unit,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PageGeometry:
        return cls(
            page_index=int(data["page_index"]),
            media_box=Rect.from_dict(data["media_box"]),
            crop_box=Rect.from_dict(data["crop_box"]),
            rotation=int(data.get("rotation", 0)),
            user_unit=float(data.get("user_unit", 1.0)),
        )


@dataclass
class VisualTransform:
    """Affine scale + translation in normalized visual coordinates ``[0, 1] x [0, 1]``."""

    sx: float = 1.0
    sy: float = 1.0
    tx: float = 0.0
    ty: float = 0.0
    quality: float = 1.0

    def is_identity(self, tol: float = 1e-6) -> bool:
        return (
            abs(self.sx - 1.0) <= tol
            and abs(self.sy - 1.0) <= tol
            and abs(self.tx) <= tol
            and abs(self.ty) <= tol
        )

    def to_dict(self) -> dict[str, float]:
        return {
            "sx": self.sx,
            "sy": self.sy,
            "tx": self.tx,
            "ty": self.ty,
            "quality": self.quality,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VisualTransform:
        return cls(
            sx=float(data.get("sx", 1.0)),
            sy=float(data.get("sy", 1.0)),
            tx=float(data.get("tx", 0.0)),
            ty=float(data.get("ty", 0.0)),
            quality=float(data.get("quality", 1.0)),
        )


@dataclass
class PageMappingEntry:
    """Single source-page to target-page mapping row."""

    source_page: int
    target_page: int | None
    confidence: float = 1.0
    method: str = "manual"
    pinned: bool = False
    visual_transform: VisualTransform | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_page": self.source_page,
            "target_page": self.target_page,
            "confidence": self.confidence,
            "method": self.method,
            "pinned": self.pinned,
            "visual_transform": (
                self.visual_transform.to_dict() if self.visual_transform else None
            ),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PageMappingEntry:
        vt = data.get("visual_transform")
        return cls(
            source_page=int(data["source_page"]),
            target_page=(
                int(data["target_page"]) if data.get("target_page") is not None else None
            ),
            confidence=float(data.get("confidence", 1.0)),
            method=str(data.get("method", "manual")),
            pinned=bool(data.get("pinned", False)),
            visual_transform=VisualTransform.from_dict(vt) if vt else None,
        )


@dataclass
class PageMapping:
    """Full mapping between source pages and target pages."""

    entries: list[PageMappingEntry]
    source_page_count: int
    target_page_count: int
    _index_by_source: dict[int, PageMappingEntry] = field(
        default_factory=dict, init=False, repr=False
    )

    def __post_init__(self) -> None:
        self.rebuild_index()

    def rebuild_index(self) -> None:
        self._index_by_source = {e.source_page: e for e in self.entries}

    def get_entry(self, src_idx: int) -> PageMappingEntry | None:
        return self._index_by_source.get(src_idx)

    def map_page(self, src_idx: int) -> int | None:
        entry = self._index_by_source.get(src_idx)
        return entry.target_page if entry is not None else None

    def nearest_mapped(self, src_idx: int) -> int | None:
        """Return the target page of the closest mapped source page to ``src_idx``."""
        best_dist: int | None = None
        best_target: int | None = None
        for entry in self.entries:
            if entry.target_page is None:
                continue
            dist = abs(entry.source_page - src_idx)
            if best_dist is None or dist < best_dist:
                best_dist = dist
                best_target = entry.target_page
        return best_target

    def set_mapping(
        self,
        src_idx: int,
        tgt_idx: int | None,
        *,
        method: str = "manual",
        confidence: float = 1.0,
        pinned: bool = False,
    ) -> None:
        entry = self._index_by_source.get(src_idx)
        if entry is None:
            entry = PageMappingEntry(
                source_page=src_idx,
                target_page=tgt_idx,
                confidence=confidence,
                method=method,
                pinned=pinned,
            )
            self.entries.append(entry)
            self.entries.sort(key=lambda e: e.source_page)
            self._index_by_source[src_idx] = entry
        else:
            entry.target_page = tgt_idx
            entry.method = method
            entry.confidence = confidence
            entry.pinned = pinned

    def mapped_count(self) -> int:
        return sum(1 for e in self.entries if e.target_page is not None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_page_count": self.source_page_count,
            "target_page_count": self.target_page_count,
            "entries": [e.to_dict() for e in self.entries],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PageMapping:
        return cls(
            entries=[PageMappingEntry.from_dict(e) for e in data.get("entries", [])],
            source_page_count=int(data["source_page_count"]),
            target_page_count=int(data["target_page_count"]),
        )


@dataclass
class DestinationSpec:
    """Normalized representation of a PDF destination or action."""

    dest_type: str  # "goto", "uri", "named", "gotor", "other", "none"
    page_index: int | None = None
    fit_type: str | None = None  # "XYZ", "Fit", "FitH", "FitV", "FitR", "FitB", "FitBH", "FitBV"
    params: list[float | None] = field(default_factory=list)
    uri: str | None = None
    named_dest: str | None = None
    raw_action_type: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "dest_type": self.dest_type,
            "page_index": self.page_index,
            "fit_type": self.fit_type,
            "params": self.params,
            "uri": self.uri,
            "named_dest": self.named_dest,
            "raw_action_type": self.raw_action_type,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DestinationSpec:
        return cls(
            dest_type=str(data.get("dest_type", "none")),
            page_index=(
                int(data["page_index"]) if data.get("page_index") is not None else None
            ),
            fit_type=data.get("fit_type"),
            params=[
                float(p) if p is not None else None for p in data.get("params", [])
            ],
            uri=data.get("uri"),
            named_dest=data.get("named_dest"),
            raw_action_type=data.get("raw_action_type"),
        )


@dataclass
class OutlineNode:
    """Hierarchical bookmark / outline node."""

    title: str
    dest: DestinationSpec | None = None
    color: list[float] | None = None
    flags: int = 0
    is_open: bool = True
    children: list[OutlineNode] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "dest": self.dest.to_dict() if self.dest else None,
            "color": self.color,
            "flags": self.flags,
            "is_open": self.is_open,
            "children": [c.to_dict() for c in self.children],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OutlineNode:
        dest = data.get("dest")
        return cls(
            title=str(data.get("title", "")),
            dest=DestinationSpec.from_dict(dest) if dest else None,
            color=[float(c) for c in data["color"]] if data.get("color") else None,
            flags=int(data.get("flags", 0)),
            is_open=bool(data.get("is_open", True)),
            children=[cls.from_dict(c) for c in data.get("children", [])],
        )


@dataclass
class PageLabelRule:
    """A single ``/PageLabels`` range rule."""

    start_page: int
    style: str | None = "D"  # "D", "R", "r", "A", "a", or None (no numbering)
    prefix: str = ""
    start_number: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_page": self.start_page,
            "style": self.style,
            "prefix": self.prefix,
            "start_number": self.start_number,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PageLabelRule:
        return cls(
            start_page=int(data["start_page"]),
            style=data.get("style"),
            prefix=str(data.get("prefix", "")),
            start_number=int(data.get("start_number", 1)),
        )


@dataclass
class LinkRecord:
    """Extracted PDF link annotation on a source page."""

    page_index: int
    rect: Rect
    dest: DestinationSpec | None = None
    quad_points: list[float] | None = None
    border: list[float] | None = None
    color: list[float] | None = None
    highlight_mode: str | None = None
    source_objgen: tuple[int, int] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_index": self.page_index,
            "rect": self.rect.to_dict(),
            "dest": self.dest.to_dict() if self.dest else None,
            "quad_points": self.quad_points,
            "border": self.border,
            "color": self.color,
            "highlight_mode": self.highlight_mode,
            "source_objgen": list(self.source_objgen) if self.source_objgen else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LinkRecord:
        dest = data.get("dest")
        objgen = data.get("source_objgen")
        return cls(
            page_index=int(data["page_index"]),
            rect=Rect.from_dict(data["rect"]),
            dest=DestinationSpec.from_dict(dest) if dest else None,
            quad_points=(
                [float(x) for x in data["quad_points"]]
                if data.get("quad_points") is not None
                else None
            ),
            border=(
                [float(x) for x in data["border"]]
                if data.get("border") is not None
                else None
            ),
            color=(
                [float(x) for x in data["color"]]
                if data.get("color") is not None
                else None
            ),
            highlight_mode=data.get("highlight_mode"),
            source_objgen=(int(objgen[0]), int(objgen[1])) if objgen else None,
        )


@dataclass
class AnnotationRecord:
    """Extracted PDF markup/comment annotation on a source page."""

    page_index: int
    subtype: str  # e.g. "Highlight", "Text", "FreeText", "Ink", "Stamp", etc.
    rect: Rect
    contents: str = ""
    author: str = ""
    subject: str = ""
    nm: str | None = None
    created: str | None = None
    modified: str | None = None
    color: list[float] | None = None
    interior_color: list[float] | None = None
    opacity: float | None = None
    flags: int = 0
    quad_points: list[float] | None = None
    ink_list: list[list[float]] | None = None
    vertices: list[float] | None = None
    line_coords: list[float] | None = None
    callout_line: list[float] | None = None
    icon_name: str | None = None
    irt_nm: str | None = None
    irt_objgen: tuple[int, int] | None = None
    popup_rect: Rect | None = None
    popup_open: bool = False
    rich_text: str | None = None
    border_width: float | None = None
    source_objgen: tuple[int, int] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_index": self.page_index,
            "subtype": self.subtype,
            "rect": self.rect.to_dict(),
            "contents": self.contents,
            "author": self.author,
            "subject": self.subject,
            "nm": self.nm,
            "created": self.created,
            "modified": self.modified,
            "color": self.color,
            "interior_color": self.interior_color,
            "opacity": self.opacity,
            "flags": self.flags,
            "quad_points": self.quad_points,
            "ink_list": self.ink_list,
            "vertices": self.vertices,
            "line_coords": self.line_coords,
            "callout_line": self.callout_line,
            "icon_name": self.icon_name,
            "irt_nm": self.irt_nm,
            "irt_objgen": list(self.irt_objgen) if self.irt_objgen else None,
            "popup_rect": self.popup_rect.to_dict() if self.popup_rect else None,
            "popup_open": self.popup_open,
            "rich_text": self.rich_text,
            "border_width": self.border_width,
            "source_objgen": list(self.source_objgen) if self.source_objgen else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AnnotationRecord:
        irt_obj = data.get("irt_objgen")
        src_obj = data.get("source_objgen")
        popup = data.get("popup_rect")
        return cls(
            page_index=int(data["page_index"]),
            subtype=str(data["subtype"]),
            rect=Rect.from_dict(data["rect"]),
            contents=str(data.get("contents", "")),
            author=str(data.get("author", "")),
            subject=str(data.get("subject", "")),
            nm=data.get("nm"),
            created=data.get("created"),
            modified=data.get("modified"),
            color=[float(x) for x in data["color"]] if data.get("color") else None,
            interior_color=(
                [float(x) for x in data["interior_color"]]
                if data.get("interior_color")
                else None
            ),
            opacity=float(data["opacity"]) if data.get("opacity") is not None else None,
            flags=int(data.get("flags", 0)),
            quad_points=(
                [float(x) for x in data["quad_points"]]
                if data.get("quad_points") is not None
                else None
            ),
            ink_list=(
                [[float(v) for v in stroke] for stroke in data["ink_list"]]
                if data.get("ink_list") is not None
                else None
            ),
            vertices=(
                [float(x) for x in data["vertices"]]
                if data.get("vertices") is not None
                else None
            ),
            line_coords=(
                [float(x) for x in data["line_coords"]]
                if data.get("line_coords") is not None
                else None
            ),
            callout_line=(
                [float(x) for x in data["callout_line"]]
                if data.get("callout_line") is not None
                else None
            ),
            icon_name=data.get("icon_name"),
            irt_nm=data.get("irt_nm"),
            irt_objgen=(int(irt_obj[0]), int(irt_obj[1])) if irt_obj else None,
            popup_rect=Rect.from_dict(popup) if popup else None,
            popup_open=bool(data.get("popup_open", False)),
            rich_text=data.get("rich_text"),
            border_width=(
                float(data["border_width"])
                if data.get("border_width") is not None
                else None
            ),
            source_objgen=(int(src_obj[0]), int(src_obj[1])) if src_obj else None,
        )


@dataclass
class MetadataRecord:
    """Document metadata, viewer settings, and named destinations."""

    docinfo: dict[str, str] = field(default_factory=dict)
    page_layout: str | None = None
    page_mode: str | None = None
    viewer_preferences: dict[str, Any] = field(default_factory=dict)
    named_destinations: dict[str, DestinationSpec] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "docinfo": self.docinfo,
            "page_layout": self.page_layout,
            "page_mode": self.page_mode,
            "viewer_preferences": self.viewer_preferences,
            "named_destinations": {
                k: v.to_dict() for k, v in self.named_destinations.items()
            },
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MetadataRecord:
        return cls(
            docinfo={str(k): str(v) for k, v in data.get("docinfo", {}).items()},
            page_layout=data.get("page_layout"),
            page_mode=data.get("page_mode"),
            viewer_preferences=dict(data.get("viewer_preferences", {})),
            named_destinations={
                str(k): DestinationSpec.from_dict(v)
                for k, v in data.get("named_destinations", {}).items()
            },
        )


@dataclass
class TransferOptions:
    """Configuration controlling a transfer or import run."""

    categories: set[TransferCategory] = field(
        default_factory=lambda: {
            TransferCategory.OUTLINE,
            TransferCategory.LINKS,
            TransferCategory.PAGE_LABELS,
            TransferCategory.ANNOTATIONS,
        }
    )
    merge_policies: dict[TransferCategory, MergePolicy] = field(
        default_factory=lambda: {
            TransferCategory.OUTLINE: MergePolicy.REPLACE,
            TransferCategory.LINKS: MergePolicy.MERGE,
            TransferCategory.PAGE_LABELS: MergePolicy.REPLACE,
            TransferCategory.ANNOTATIONS: MergePolicy.MERGE,
            TransferCategory.METADATA: MergePolicy.MERGE,
        }
    )
    alignment_mode: AlignmentMode = AlignmentMode.PAGE_BOX
    unmapped_policy: UnmappedPolicy = UnmappedPolicy.PRESERVE_UNLINKED
    in_place: bool = False
    create_backup: bool = True
    dry_run: bool = False
    dedupe_iou_threshold: float = 0.85

    def policy_for(self, category: TransferCategory) -> MergePolicy:
        if category not in self.categories:
            return MergePolicy.SKIP
        return self.merge_policies.get(category, MergePolicy.MERGE)


@dataclass
class CategoryStats:
    """Per-category counters produced during transfer/import."""

    added: int = 0
    replaced: int = 0
    merged_existing: int = 0
    skipped_duplicate: int = 0
    skipped_unmapped: int = 0
    snapped_unmapped: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "added": self.added,
            "replaced": self.replaced,
            "merged_existing": self.merged_existing,
            "skipped_duplicate": self.skipped_duplicate,
            "skipped_unmapped": self.skipped_unmapped,
            "snapped_unmapped": self.snapped_unmapped,
        }


@dataclass
class TransferReport:
    """Summary report returned by ``TransferEngine``."""

    stats: dict[TransferCategory, CategoryStats] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    output_path: Path | None = None
    backup_path: Path | None = None
    dry_run: bool = False
    mapped_pages: int = 0
    unmapped_pages: int = 0

    def stat_for(self, category: TransferCategory) -> CategoryStats:
        if category not in self.stats:
            self.stats[category] = CategoryStats()
        return self.stats[category]


class BatchMappingMode(str, Enum):
    """Page mapping strategy assigned to a queued batch job."""

    IDENTITY = "identity"
    OFFSET = "offset"
    RANGES = "ranges"
    AUTO_MATCH = "auto_match"
    CUSTOM = "custom"


class BatchJobStatus(str, Enum):
    """Execution status of a queued batch job."""

    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    DRY_RUN_OK = "dry_run_ok"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PairMatchKind(str, Enum):
    """How a source and target file were paired together."""

    EXACT = "exact"
    NORMALIZED = "normalized"
    FUZZY = "fuzzy"
    MANUAL = "manual"
    UNPAIRED = "unpaired"


_BUNDLE_SUFFIXES = (".pdfclone.zip", ".pdfclone.json", ".xfdf")


@dataclass
class BatchJob:
    """Single source-to-target job in a transfer queue or batch manifest."""

    source_path: Path | None = None
    target_path: Path | None = None
    output_path: Path | None = None
    enabled: bool = True
    mapping_mode: BatchMappingMode = BatchMappingMode.IDENTITY
    offset: int = 0
    ranges: str = ""
    map_file: Path | None = None
    source_password: str = ""
    target_password: str = ""
    in_place_override: bool | None = None
    create_backup_override: bool | None = None
    pair_match_kind: PairMatchKind = PairMatchKind.MANUAL
    pair_confidence: float = 1.0
    pair_pinned: bool = False

    # Transient runtime state (not persisted to manifests)
    mapping: PageMapping | None = None
    status: BatchJobStatus = BatchJobStatus.PENDING
    report: TransferReport | None = None
    error: str = ""

    @property
    def is_bundle(self) -> bool:
        """Return True when ``source_path`` points to a portable bundle or XFDF."""
        if self.source_path is None:
            return False
        return self.source_path.name.lower().endswith(_BUNDLE_SUFFIXES)

    def pair_match_summary(self) -> str:
        """Return a short human-readable badge describing how this pair was matched."""
        if self.source_path is None or self.target_path is None:
            return "Unpaired"
        if self.pair_match_kind == PairMatchKind.MANUAL:
            return "Manual ★" if self.pair_pinned else "Manual"
        if self.pair_match_kind == PairMatchKind.EXACT:
            return "Exact"
        if self.pair_match_kind == PairMatchKind.NORMALIZED:
            return "Normalized"
        if self.pair_match_kind == PairMatchKind.FUZZY:
            pct = int(round(max(0.0, min(1.0, self.pair_confidence)) * 100))
            return f"Fuzzy ({pct}%)"
        return "Unpaired"

    def mapping_summary(self) -> str:
        """Return a short human-readable summary of this job's page mapping."""
        if self.mapping_mode == BatchMappingMode.CUSTOM:
            if self.mapping is not None:
                return f"Custom ({self.mapping.mapped_count()}/{self.mapping.source_page_count})"
            return "Custom"
        if self.mapping_mode == BatchMappingMode.AUTO_MATCH:
            if self.mapping is not None:
                return f"Auto ({self.mapping.mapped_count()}/{self.mapping.source_page_count})"
            return "Auto-Match"
        if self.mapping_mode == BatchMappingMode.OFFSET:
            return f"Offset {self.offset:+d}"
        if self.mapping_mode == BatchMappingMode.RANGES:
            return f"Ranges: {self.ranges}" if self.ranges else "Ranges"
        return "1:1"

    def to_manifest_dict(self) -> dict[str, Any]:
        """Serialize job configuration to a manifest dictionary (omits passwords)."""
        data: dict[str, Any] = {
            "source": str(self.source_path) if self.source_path is not None else None,
            "target": str(self.target_path) if self.target_path is not None else None,
            "output": str(self.output_path) if self.output_path is not None else None,
        }
        if not self.enabled:
            data["enabled"] = False
        if self.mapping_mode != BatchMappingMode.IDENTITY:
            data["mapping_mode"] = self.mapping_mode.value
        if self.offset != 0:
            data["offset"] = self.offset
        if self.ranges:
            data["ranges"] = self.ranges
        if self.map_file is not None:
            data["map_file"] = str(self.map_file)
        if self.in_place_override is not None:
            data["in_place"] = self.in_place_override
        if self.create_backup_override is not None:
            data["create_backup"] = self.create_backup_override
        if self.pair_pinned:
            data["pair_pinned"] = True
        if self.pair_match_kind != PairMatchKind.MANUAL:
            data["pair_match_kind"] = self.pair_match_kind.value
            if self.pair_match_kind == PairMatchKind.FUZZY:
                data["pair_confidence"] = round(self.pair_confidence, 4)
        return data

    @classmethod
    def from_manifest_dict(cls, data: dict[str, Any]) -> BatchJob:
        """Deserialize a job from a manifest dictionary (minimal or extended)."""
        raw_src = data.get("source")
        raw_tgt = data.get("target")
        raw_out = data.get("output")
        raw_map = data.get("map_file")
        raw_mode = data.get("mapping_mode", BatchMappingMode.IDENTITY.value)
        try:
            mode = BatchMappingMode(str(raw_mode))
        except ValueError:
            mode = BatchMappingMode.IDENTITY
        raw_match = data.get("pair_match_kind", PairMatchKind.MANUAL.value)
        try:
            match_kind = PairMatchKind(str(raw_match))
        except ValueError:
            match_kind = PairMatchKind.MANUAL
        in_place_val = data.get("in_place")
        create_backup_val = data.get("create_backup")
        return cls(
            source_path=Path(raw_src) if raw_src else None,
            target_path=Path(raw_tgt) if raw_tgt else None,
            output_path=Path(raw_out) if raw_out else None,
            enabled=bool(data.get("enabled", True)),
            mapping_mode=mode,
            offset=int(data.get("offset", 0)),
            ranges=str(data.get("ranges", "")),
            map_file=Path(raw_map) if raw_map else None,
            in_place_override=bool(in_place_val) if in_place_val is not None else None,
            create_backup_override=(
                bool(create_backup_val) if create_backup_val is not None else None
            ),
            pair_match_kind=match_kind,
            pair_confidence=float(data.get("pair_confidence", 1.0)),
            pair_pinned=bool(data.get("pair_pinned", False)),
        )


@dataclass
class BatchJobResult:
    """Outcome of executing a single ``BatchJob``."""

    index: int
    job: BatchJob
    report: TransferReport | None = None
    error: Exception | None = None
    cancelled: bool = False

    @property
    def ok(self) -> bool:
        return self.error is None and not self.cancelled and self.report is not None
