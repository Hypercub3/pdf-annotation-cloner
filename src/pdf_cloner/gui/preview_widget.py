"""Side-by-side PDF page preview with overlaid annotation/link/outline boxes and manual nudge."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import fitz
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QDoubleSpinBox,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from pdf_cloner.geometry import PageCoordTransformer, pdf_to_visual
from pdf_cloner.gui.widgets import FlowBar
from pdf_cloner.models import (
    AlignmentMode,
    AnnotationRecord,
    LinkRecord,
    OutlineNode,
    PageGeometry,
    PageMapping,
    Rect,
    VisualTransform,
)
from pdf_cloner.pdf_io import open_fitz


@dataclass
class OverlayBox:
    kind: str  # "link", "annot", "outline"
    rect: Rect
    label: str = ""


class PageCanvasWidget(QGraphicsView):
    """Zoomable/pannable QGraphicsView rendering a single PDF page + overlay boxes."""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self._title = title
        self._pixmap_w = 0
        self._pixmap_h = 0

    def wheelEvent(self, event) -> None:  # type: ignore[override]
        factor = 1.15 if event.angleDelta().y() > 0 else 1.0 / 1.15
        self.scale(factor, factor)

    def clear_page(self) -> None:
        self._scene.clear()
        self._pixmap_w = 0
        self._pixmap_h = 0

    def render_page(
        self,
        doc: fitz.Document | None,
        page_index: int | None,
        geom: PageGeometry | None,
        overlays: list[OverlayBox],
        *,
        dpi: int = 110,
    ) -> None:
        self._scene.clear()
        if doc is None or page_index is None or not (0 <= page_index < len(doc)):
            self._scene.addText(f"{self._title}: No page")
            return

        page = doc[page_index]
        zoom = dpi / 72.0
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        img = QImage(
            pix.samples,
            pix.width,
            pix.height,
            pix.stride,
            QImage.Format.Format_RGB888,
        ).copy()
        self._pixmap_w = pix.width
        self._pixmap_h = pix.height
        self._scene.addPixmap(QPixmap.fromImage(img))

        if geom is not None:
            for ov in overlays:
                u0, v0 = pdf_to_visual(ov.rect.x0, ov.rect.y1, geom)
                u1, v1 = pdf_to_visual(ov.rect.x1, ov.rect.y0, geom)
                x0 = min(u0, u1) * pix.width
                y0 = min(v0, v1) * pix.height
                w = max(4.0, abs(u1 - u0) * pix.width)
                h = max(4.0, abs(v1 - v0) * pix.height)

                if ov.kind == "link":
                    pen = QPen(QColor(30, 136, 229), 2)
                    brush = QColor(30, 136, 229, 40)
                elif ov.kind == "outline":
                    pen = QPen(QColor(46, 125, 50), 2, Qt.PenStyle.DashLine)
                    brush = QColor(46, 125, 50, 30)
                else:
                    pen = QPen(QColor(245, 124, 0), 2)
                    brush = QColor(245, 124, 0, 50)

                item = QGraphicsRectItem(x0, y0, w, h)
                item.setPen(pen)
                item.setBrush(brush)
                if ov.label:
                    item.setToolTip(ov.label)
                self._scene.addItem(item)

        self._scene.setSceneRect(0, 0, pix.width, pix.height)
        self.fitInView(self._scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)


class SideBySidePreviewWidget(QWidget):
    """Source & Target page preview with live projected overlays and alignment nudge."""

    compute_align_requested = Signal(int, int)
    nudge_changed = Signal(int, object, bool)  # src_idx, VisualTransform, apply_all

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._src_doc: fitz.Document | None = None
        self._tgt_doc: fitz.Document | None = None
        self._src_geoms: list[PageGeometry] = []
        self._tgt_geoms: list[PageGeometry] = []
        self._links: list[LinkRecord] = []
        self._annots: list[AnnotationRecord] = []
        self._outline: list[OutlineNode] = []
        self._mapping: PageMapping | None = None
        self._alignment_mode: AlignmentMode = AlignmentMode.PAGE_BOX

        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)

        # Top controls (responsive wrapping bar so preview tab never locks window width)
        bar = FlowBar(margin=0, h_spacing=6, v_spacing=4)
        bar.addWidget(QLabel("Source Page:"))
        self.src_page_spin = QSpinBox()
        self.src_page_spin.setMinimum(1)
        self.src_page_spin.setMaximum(1)
        self.src_page_spin.valueChanged.connect(self._on_page_changed)
        bar.addWidget(self.src_page_spin)

        self.mapped_label = QLabel("-> Target: -")
        bar.addWidget(self.mapped_label)

        self.btn_auto_align_page = QPushButton("Auto-Align This Page")
        self.btn_auto_align_page.clicked.connect(self._request_align_page)
        bar.addWidget(self.btn_auto_align_page)

        # Manual nudge controls
        bar.addWidget(QLabel("ΔX%:"))
        self.dx_spin = QDoubleSpinBox()
        self.dx_spin.setRange(-50.0, 50.0)
        self.dx_spin.setSingleStep(0.25)
        self.dx_spin.valueChanged.connect(self._on_nudge_edited)
        bar.addWidget(self.dx_spin)

        bar.addWidget(QLabel("ΔY%:"))
        self.dy_spin = QDoubleSpinBox()
        self.dy_spin.setRange(-50.0, 50.0)
        self.dy_spin.setSingleStep(0.25)
        self.dy_spin.valueChanged.connect(self._on_nudge_edited)
        bar.addWidget(self.dy_spin)

        bar.addWidget(QLabel("ScaleX:"))
        self.sx_spin = QDoubleSpinBox()
        self.sx_spin.setRange(0.5, 2.0)
        self.sx_spin.setSingleStep(0.01)
        self.sx_spin.setDecimals(3)
        self.sx_spin.setValue(1.0)
        self.sx_spin.valueChanged.connect(self._on_nudge_edited)
        bar.addWidget(self.sx_spin)

        bar.addWidget(QLabel("ScaleY:"))
        self.sy_spin = QDoubleSpinBox()
        self.sy_spin.setRange(0.5, 2.0)
        self.sy_spin.setSingleStep(0.01)
        self.sy_spin.setDecimals(3)
        self.sy_spin.setValue(1.0)
        self.sy_spin.valueChanged.connect(self._on_nudge_edited)
        bar.addWidget(self.sy_spin)

        self.btn_apply_all = QPushButton("Apply Nudge to All")
        self.btn_apply_all.clicked.connect(lambda: self._emit_nudge(apply_all=True))
        bar.addWidget(self.btn_apply_all)

        self.btn_reset_nudge = QPushButton("Reset")
        self.btn_reset_nudge.clicked.connect(self._reset_nudge)
        bar.addWidget(self.btn_reset_nudge)

        root.addWidget(bar)

        # Canvases in a horizontal splitter so user can resize Source vs Target preview too
        canvas_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.src_canvas = PageCanvasWidget("Source")
        self.tgt_canvas = PageCanvasWidget("Target")
        self.src_canvas.setMinimumSize(100, 120)
        self.tgt_canvas.setMinimumSize(100, 120)
        canvas_splitter.addWidget(self.src_canvas)
        canvas_splitter.addWidget(self.tgt_canvas)
        root.addWidget(canvas_splitter, 1)

        legend = QLabel(
            "Overlays:  Blue = Link   |   Orange = Comment/Annotation   |   Green = Outline XYZ target"
        )
        legend.setStyleSheet("color: #666; font-size: 11px;")
        legend.setMinimumWidth(0)
        legend.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        root.addWidget(legend)

    def close_docs(self) -> None:
        if self._src_doc is not None:
            self._src_doc.close()
            self._src_doc = None
        if self._tgt_doc is not None:
            self._tgt_doc.close()
            self._tgt_doc = None

    def set_source(
        self,
        path: Path | None,
        password: str,
        geoms: list[PageGeometry],
        links: list[LinkRecord],
        annots: list[AnnotationRecord],
        outline: list[OutlineNode],
    ) -> None:
        if self._src_doc is not None:
            self._src_doc.close()
            self._src_doc = None
        if path is not None and path.suffix.lower() == ".pdf" and path.is_file():
            try:
                self._src_doc = open_fitz(path, password)
            except Exception:  # noqa: BLE001
                self._src_doc = None
        self._src_geoms = geoms
        self._links = links
        self._annots = annots
        self._outline = outline
        self.src_page_spin.setMaximum(max(1, len(geoms)))
        self.refresh()

    def set_target(
        self,
        path: Path | None,
        password: str,
        geoms: list[PageGeometry],
    ) -> None:
        if self._tgt_doc is not None:
            self._tgt_doc.close()
            self._tgt_doc = None
        if path is not None and path.is_file():
            try:
                self._tgt_doc = open_fitz(path, password)
            except Exception:  # noqa: BLE001
                self._tgt_doc = None
        self._tgt_geoms = geoms
        self.refresh()

    def set_mapping(self, mapping: PageMapping | None, mode: AlignmentMode) -> None:
        self._mapping = mapping
        self._alignment_mode = mode
        self._sync_nudge_boxes()
        self.refresh()

    def jump_to_source_page(self, src_idx: int) -> None:
        self.src_page_spin.setValue(src_idx + 1)

    def _current_src_idx(self) -> int:
        return self.src_page_spin.value() - 1

    def _sync_nudge_boxes(self) -> None:
        vt = VisualTransform()
        if self._mapping is not None:
            entry = self._mapping.get_entry(self._current_src_idx())
            if entry and entry.visual_transform is not None:
                vt = entry.visual_transform
        for w in (self.dx_spin, self.dy_spin, self.sx_spin, self.sy_spin):
            w.blockSignals(True)
        self.dx_spin.setValue(round(vt.tx * 100.0, 2))
        self.dy_spin.setValue(round(vt.ty * 100.0, 2))
        self.sx_spin.setValue(round(vt.sx, 3))
        self.sy_spin.setValue(round(vt.sy, 3))
        for w in (self.dx_spin, self.dy_spin, self.sx_spin, self.sy_spin):
            w.blockSignals(False)

    def _on_page_changed(self) -> None:
        self._sync_nudge_boxes()
        self.refresh()

    def _on_nudge_edited(self) -> None:
        self._emit_nudge(apply_all=False)

    def _emit_nudge(self, apply_all: bool) -> None:
        vt = VisualTransform(
            sx=self.sx_spin.value(),
            sy=self.sy_spin.value(),
            tx=self.dx_spin.value() / 100.0,
            ty=self.dy_spin.value() / 100.0,
            quality=1.0,
        )
        self.nudge_changed.emit(self._current_src_idx(), vt, apply_all)
        self.refresh()

    def _reset_nudge(self) -> None:
        for w, val in (
            (self.dx_spin, 0.0),
            (self.dy_spin, 0.0),
            (self.sx_spin, 1.0),
            (self.sy_spin, 1.0),
        ):
            w.blockSignals(True)
            w.setValue(val)
            w.blockSignals(False)
        self._emit_nudge(apply_all=False)

    def _request_align_page(self) -> None:
        src_idx = self._current_src_idx()
        tgt_idx = self._mapping.map_page(src_idx) if self._mapping else None
        if tgt_idx is not None:
            self.compute_align_requested.emit(src_idx, tgt_idx)

    def _overlays_for_source_page(self, src_idx: int) -> list[OverlayBox]:
        ov: list[OverlayBox] = []
        for lnk in self._links:
            if lnk.page_index == src_idx:
                ov.append(OverlayBox("link", lnk.rect, "Link"))
        for ann in self._annots:
            if ann.page_index == src_idx:
                lbl = f"{ann.subtype}: {ann.contents[:60]}" if ann.contents else ann.subtype
                ov.append(OverlayBox("annot", ann.rect, lbl))

        def _walk(nodes: list[OutlineNode]) -> None:
            for n in nodes:
                if n.dest and n.dest.page_index == src_idx and n.dest.params:
                    x = n.dest.params[0] if len(n.dest.params) > 0 and n.dest.params[0] is not None else 40.0
                    y = n.dest.params[1] if len(n.dest.params) > 1 and n.dest.params[1] is not None else 700.0
                    ov.append(
                        OverlayBox("outline", Rect(x - 8, y - 8, x + 8, y + 8), f"Bookmark: {n.title}")
                    )
                _walk(n.children)

        _walk(self._outline)
        return ov

    def refresh(self) -> None:
        src_idx = self._current_src_idx()
        src_geom = self._src_geoms[src_idx] if src_idx < len(self._src_geoms) else None
        src_overlays = self._overlays_for_source_page(src_idx)
        self.src_canvas.render_page(self._src_doc, src_idx, src_geom, src_overlays)

        tgt_idx = self._mapping.map_page(src_idx) if self._mapping else None
        if tgt_idx is None:
            self.mapped_label.setText("-> Target: UNMAPPED")
            self.tgt_canvas.clear_page()
            return

        self.mapped_label.setText(f"-> Target: Page {tgt_idx + 1}")
        tgt_geom = self._tgt_geoms[tgt_idx] if tgt_idx < len(self._tgt_geoms) else None
        tgt_overlays: list[OverlayBox] = []
        if src_geom is not None and tgt_geom is not None:
            entry = self._mapping.get_entry(src_idx) if self._mapping else None
            vt = entry.visual_transform if entry else None
            mode = self._alignment_mode
            if vt is not None and not vt.is_identity():
                mode = AlignmentMode.CONTENT_AWARE
            transformer = PageCoordTransformer(src_geom, tgt_geom, mode=mode, visual_transform=vt)
            for item in src_overlays:
                tgt_overlays.append(
                    OverlayBox(item.kind, transformer.transform_rect(item.rect), item.label)
                )

        self.tgt_canvas.render_page(self._tgt_doc, tgt_idx, tgt_geom, tgt_overlays)
