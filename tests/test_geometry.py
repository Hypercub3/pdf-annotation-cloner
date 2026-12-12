"""Tests for visual normalization, rotation handling, and coordinate transformations."""

from __future__ import annotations

import pytest

from pdf_cloner.geometry import PageCoordTransformer, pdf_to_visual, rect_iou, visual_to_pdf
from pdf_cloner.models import AlignmentMode, PageGeometry, Rect, VisualTransform


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_pdf_visual_round_trip_with_crop_offset(rotation: int) -> None:
    geom = PageGeometry(
        page_index=0,
        media_box=Rect(0, 0, 650, 850),
        crop_box=Rect(30, 50, 610, 790),
        rotation=rotation,
    )
    for x, y in [(30, 50), (610, 790), (150, 320), (480, 640)]:
        u, v = pdf_to_visual(x, y, geom)
        rx, ry = visual_to_pdf(u, v, geom)
        assert abs(rx - x) < 1e-6
        assert abs(ry - y) < 1e-6


def test_page_box_proportional_mapping_letter_to_a4() -> None:
    src = PageGeometry(0, Rect(0, 0, 612, 792), Rect(0, 0, 612, 792), rotation=0)
    tgt = PageGeometry(0, Rect(0, 0, 595, 842), Rect(0, 0, 595, 842), rotation=0)
    t = PageCoordTransformer(src, tgt, mode=AlignmentMode.PAGE_BOX)

    # Center of source should map to center of target
    cx, cy = t.transform_point(306.0, 396.0)
    assert abs(cx - 297.5) < 1e-6
    assert abs(cy - 421.0) < 1e-6

    r = t.transform_rect(Rect(100, 200, 300, 400))
    assert r.x0 < r.x1 and r.y0 < r.y1


def test_content_aware_transform_and_iou() -> None:
    src = PageGeometry(0, Rect(0, 0, 600, 800), Rect(0, 0, 600, 800), rotation=0)
    tgt = PageGeometry(0, Rect(0, 0, 600, 800), Rect(0, 0, 600, 800), rotation=0)
    vt = VisualTransform(sx=1.0, sy=1.0, tx=0.1, ty=0.05)
    t = PageCoordTransformer(src, tgt, mode=AlignmentMode.CONTENT_AWARE, visual_transform=vt)

    nx, ny = t.transform_point(300.0, 400.0)
    assert abs(nx - 360.0) < 1e-4
    assert abs(ny - 360.0) < 1e-4  # +0.05 in visual v (top-down) = -40 in PDF y

    assert rect_iou(Rect(0, 0, 10, 10), Rect(0, 0, 10, 10)) == pytest.approx(1.0)
    assert rect_iou(Rect(0, 0, 10, 10), Rect(20, 20, 30, 30)) == 0.0
