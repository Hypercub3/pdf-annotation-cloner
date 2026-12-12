"""PDF coordinate geometry, rotation normalization, and bounding-box utilities."""

from __future__ import annotations

from pdf_cloner.models import AlignmentMode, PageGeometry, Rect, VisualTransform


def _normalize_rotation(rotation: int) -> int:
    """Normalize PDF page ``/Rotate`` to one of ``0, 90, 180, 270``."""
    return int(rotation) % 360


def pdf_to_visual(x: float, y: float, geom: PageGeometry) -> tuple[float, float]:
    """Map PDF user-space ``(x, y)`` inside ``geom.crop_box`` to normalized visual ``(u, v)``.

    Visual coordinates have ``(0, 0)`` at the **top-left** of the displayed page and
    ``(1, 1)`` at the **bottom-right**, accounting for ``/CropBox`` origin and ``/Rotate``.
    """
    box = geom.crop_box.normalized()
    w = box.width if box.width > 1e-9 else 1.0
    h = box.height if box.height > 1e-9 else 1.0
    nx = (x - box.x0) / w
    ny = (y - box.y0) / h
    rot = _normalize_rotation(geom.rotation)

    if rot == 0:
        return nx, 1.0 - ny
    if rot == 90:
        return 1.0 - ny, 1.0 - nx
    if rot == 180:
        return 1.0 - nx, ny
    if rot == 270:
        return ny, nx
    return nx, 1.0 - ny


def visual_to_pdf(u: float, v: float, geom: PageGeometry) -> tuple[float, float]:
    """Exact inverse of :func:`pdf_to_visual`."""
    box = geom.crop_box.normalized()
    w = box.width if box.width > 1e-9 else 1.0
    h = box.height if box.height > 1e-9 else 1.0
    rot = _normalize_rotation(geom.rotation)

    if rot == 0:
        nx, ny = u, 1.0 - v
    elif rot == 90:
        nx, ny = 1.0 - v, 1.0 - u
    elif rot == 180:
        nx, ny = 1.0 - u, v
    elif rot == 270:
        nx, ny = v, u
    else:
        nx, ny = u, 1.0 - v

    return box.x0 + nx * w, box.y0 + ny * h


class PageCoordTransformer:
    """Transforms coordinates from a source page to a target page."""

    def __init__(
        self,
        src_geom: PageGeometry,
        tgt_geom: PageGeometry,
        mode: AlignmentMode = AlignmentMode.PAGE_BOX,
        visual_transform: VisualTransform | None = None,
    ) -> None:
        self.src_geom = src_geom
        self.tgt_geom = tgt_geom
        self.mode = mode
        self.visual_transform = visual_transform

    def transform_point(self, x: float, y: float) -> tuple[float, float]:
        """Transform a single ``(x, y)`` point from source PDF space to target PDF space."""
        if self.mode == AlignmentMode.EXACT:
            return float(x), float(y)

        u, v = pdf_to_visual(x, y, self.src_geom)
        if self.mode == AlignmentMode.CONTENT_AWARE and self.visual_transform is not None:
            u = self.visual_transform.sx * u + self.visual_transform.tx
            v = self.visual_transform.sy * v + self.visual_transform.ty
        return visual_to_pdf(u, v, self.tgt_geom)

    def transform_rect(self, rect: Rect) -> Rect:
        """Transform a rectangle by transforming all 4 corners and taking min/max."""
        if self.mode == AlignmentMode.EXACT:
            return rect.normalized()
        corners = [
            self.transform_point(rect.x0, rect.y0),
            self.transform_point(rect.x1, rect.y0),
            self.transform_point(rect.x1, rect.y1),
            self.transform_point(rect.x0, rect.y1),
        ]
        xs = [c[0] for c in corners]
        ys = [c[1] for c in corners]
        return Rect(min(xs), min(ys), max(xs), max(ys))

    def transform_point_list(self, coords: list[float]) -> list[float]:
        """Transform a flat ``[x0, y0, x1, y1, ...]`` coordinate list."""
        out: list[float] = []
        for i in range(0, len(coords) - 1, 2):
            tx, ty = self.transform_point(coords[i], coords[i + 1])
            out.extend([tx, ty])
        if len(coords) % 2 == 1:
            out.append(float(coords[-1]))
        return out

    def transform_quadpoints(self, coords: list[float]) -> list[float]:
        """Transform PDF ``/QuadPoints`` (groups of 8 floats = 4 points)."""
        return self.transform_point_list(coords)


def rect_iou(a: Rect, b: Rect) -> float:
    """Compute Intersection-over-Union of two rectangles."""
    na = a.normalized()
    nb = b.normalized()
    ix0 = max(na.x0, nb.x0)
    iy0 = max(na.y0, nb.y0)
    ix1 = min(na.x1, nb.x1)
    iy1 = min(na.y1, nb.y1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = na.width * na.height
    area_b = nb.width * nb.height
    union = area_a + area_b - inter
    if union <= 1e-9:
        return 0.0
    return inter / union
