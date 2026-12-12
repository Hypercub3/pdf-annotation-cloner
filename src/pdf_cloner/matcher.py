"""Page mapping builders, automatic visual+text page matching, and content-aware alignment."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

import cv2
import fitz
import numpy as np

from pdf_cloner.models import PageMapping, PageMappingEntry, VisualTransform
from pdf_cloner.pdf_io import open_fitz

ProgressCallback = Callable[[int, int, str], None]


def build_identity_mapping(src_count: int, tgt_count: int) -> PageMapping:
    """Create a 1:1 mapping for ``0 .. min(src_count, tgt_count) - 1``."""
    entries = [
        PageMappingEntry(
            source_page=i,
            target_page=(i if i < tgt_count else None),
            confidence=1.0 if i < tgt_count else 0.0,
            method="identity",
        )
        for i in range(src_count)
    ]
    return PageMapping(
        entries=entries,
        source_page_count=src_count,
        target_page_count=tgt_count,
    )


def build_offset_mapping(src_count: int, tgt_count: int, offset: int) -> PageMapping:
    """Create a global offset mapping ``target_page = source_page + offset``."""
    entries: list[PageMappingEntry] = []
    for i in range(src_count):
        t = i + offset
        valid = 0 <= t < tgt_count
        entries.append(
            PageMappingEntry(
                source_page=i,
                target_page=(t if valid else None),
                confidence=1.0 if valid else 0.0,
                method=f"offset({offset:+d})",
            )
        )
    return PageMapping(
        entries=entries,
        source_page_count=src_count,
        target_page_count=tgt_count,
    )


def parse_range_rules(rules_text: str, src_count: int, tgt_count: int) -> PageMapping:
    """Parse 1-based human range rules such as ``"1-12->1-12, 13-400->15-402, 405->406"``.

    Unmentioned source pages default to unmapped (``None``).
    """
    mapping: dict[int, int | None] = {i: None for i in range(src_count)}
    tokens = [tok.strip() for tok in re.split(r"[,;\n]+", rules_text) if tok.strip()]
    if not tokens:
        raise ValueError("Range rules string is empty.")

    pattern = re.compile(r"^(\d+)(?:\s*-\s*(\d+))?\s*->\s*(\d+)(?:\s*-\s*(\d+))?$")
    for tok in tokens:
        m = pattern.match(tok)
        if not m:
            raise ValueError(
                f"Invalid range rule '{tok}'. Expected format like '1-12->1-12' or '15->17'."
            )
        s_start = int(m.group(1))
        s_end = int(m.group(2)) if m.group(2) is not None else s_start
        t_start = int(m.group(3))
        t_end = int(m.group(4)) if m.group(4) is not None else t_start

        if s_start < 1 or s_end < s_start:
            raise ValueError(f"Invalid source range in '{tok}'.")
        if t_start < 1 or t_end < t_start:
            raise ValueError(f"Invalid target range in '{tok}'.")
        if s_end > src_count:
            raise ValueError(
                f"Source page {s_end} in '{tok}' exceeds source page count ({src_count})."
            )
        if t_end > tgt_count:
            raise ValueError(
                f"Target page {t_end} in '{tok}' exceeds target page count ({tgt_count})."
            )
        if (s_end - s_start) != (t_end - t_start):
            raise ValueError(
                f"Source and target range lengths differ in '{tok}' "
                f"({s_end - s_start + 1} vs {t_end - t_start + 1})."
            )

        for offset in range(s_end - s_start + 1):
            mapping[s_start - 1 + offset] = t_start - 1 + offset

    entries = [
        PageMappingEntry(
            source_page=i,
            target_page=mapping[i],
            confidence=1.0 if mapping[i] is not None else 0.0,
            method="range_rule" if mapping[i] is not None else "unmapped",
        )
        for i in range(src_count)
    ]
    return PageMapping(
        entries=entries,
        source_page_count=src_count,
        target_page_count=tgt_count,
    )


def _extract_content_thumbnail(page: fitz.Page, size: int = 64) -> tuple[np.ndarray, bool]:
    """Render a page to a margin-trimmed ``size x size`` float32 zero-mean thumbnail."""
    # Render at modest resolution (~48 DPI equivalent for letter page)
    rect = page.rect
    scale = min(180.0 / max(rect.width, 1.0), 180.0 / max(rect.height, 1.0))
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)

    std = float(np.std(arr))
    if std < 3.5:
        return np.zeros((size * size,), dtype=np.float32), True

    # Trim outer white margins so differing crop boxes align cleanly
    mask = arr < 240
    ys, xs = np.where(mask)
    if len(xs) > 16 and len(ys) > 16:
        y0, y1 = int(ys.min()), int(ys.max()) + 1
        x0, x1 = int(xs.min()), int(xs.max()) + 1
        cropped = arr[y0:y1, x0:x1]
    else:
        cropped = arr

    resized = cv2.resize(cropped, (size, size), interpolation=cv2.INTER_AREA).astype(np.float32)
    resized -= float(resized.mean())
    norm = float(np.linalg.norm(resized))
    if norm > 1e-6:
        resized /= norm
    else:
        return np.zeros((size * size,), dtype=np.float32), True
    return resized.reshape(-1), False


def _extract_text_tokens(page: fitz.Page) -> set[str]:
    """Extract normalized word tokens from a PDF page for similarity scoring."""
    text = page.get_text("text") or ""
    tokens = re.findall(r"[a-z0-9]{2,}", text.lower())
    return set(tokens)


def _doc_features(
    doc: fitz.Document,
    label: str,
    progress_cb: ProgressCallback | None = None,
) -> tuple[np.ndarray, list[bool], list[set[str]]]:
    n = len(doc)
    thumbs = np.zeros((n, 64 * 64), dtype=np.float32)
    blanks: list[bool] = []
    tokens: list[set[str]] = []
    for i in range(n):
        page = doc[i]
        vec, is_blank = _extract_content_thumbnail(page)
        thumbs[i] = vec
        blanks.append(is_blank)
        tokens.append(_extract_text_tokens(page))
        if progress_cb and (i % 10 == 0 or i == n - 1):
            progress_cb(i + 1, n, f"Indexing {label} page {i + 1}/{n}")
    return thumbs, blanks, tokens


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    return inter / float(len(a | b))


def auto_match_pages(
    src_path: Path | str,
    tgt_path: Path | str,
    *,
    src_password: str = "",
    tgt_password: str = "",
    min_confidence: float = 0.25,
    gap_penalty: float = 0.32,
    progress_cb: ProgressCallback | None = None,
) -> PageMapping:
    """Automatically align source and target pages using visual + text similarity + DP."""
    src_doc = open_fitz(src_path, src_password)
    tgt_doc = open_fitz(tgt_path, tgt_password)
    try:
        src_n = len(src_doc)
        tgt_n = len(tgt_doc)
        if src_n == 0 or tgt_n == 0:
            return build_identity_mapping(src_n, tgt_n)

        src_thumbs, src_blanks, src_tokens = _doc_features(src_doc, "source", progress_cb)
        tgt_thumbs, tgt_blanks, tgt_tokens = _doc_features(tgt_doc, "target", progress_cb)

        # Vectorized cosine similarity matrix (src_n x tgt_n)
        sim = np.clip(src_thumbs @ tgt_thumbs.T, 0.0, 1.0)

        # Blend text similarity where pages have text
        for i in range(src_n):
            if src_blanks[i]:
                for j in range(tgt_n):
                    if tgt_blanks[j]:
                        sim[i, j] = 0.50  # weak blank-to-blank match
                continue
            s_tok = src_tokens[i]
            for j in range(tgt_n):
                if tgt_blanks[j]:
                    continue
                t_tok = tgt_tokens[j]
                if len(s_tok) >= 3 and len(t_tok) >= 3:
                    t_score = _jaccard(s_tok, t_tok)
                    sim[i, j] = 0.35 * float(sim[i, j]) + 0.65 * t_score
                elif (len(s_tok) >= 5 and len(t_tok) < 3) or (len(t_tok) >= 5 and len(s_tok) < 3):
                    sim[i, j] *= 0.45

        if progress_cb:
            progress_cb(src_n, src_n, "Aligning page sequence...")

        # Monotonic global sequence alignment DP
        # dp[i, j] = max score aligning src[:i] with tgt[:j]
        dp = np.zeros((src_n + 1, tgt_n + 1), dtype=np.float64)
        bt = np.zeros((src_n + 1, tgt_n + 1), dtype=np.uint8)  # 1=diag, 2=skip_src, 3=skip_tgt

        for i in range(1, src_n + 1):
            dp[i, 0] = -gap_penalty * i
            bt[i, 0] = 2
        for j in range(1, tgt_n + 1):
            dp[0, j] = -gap_penalty * j
            bt[0, j] = 3

        for i in range(1, src_n + 1):
            row_sim = sim[i - 1]
            for j in range(1, tgt_n + 1):
                match_score = dp[i - 1, j - 1] + float(row_sim[j - 1])
                skip_src = dp[i - 1, j] - gap_penalty
                skip_tgt = dp[i, j - 1] - gap_penalty
                if match_score >= skip_src and match_score >= skip_tgt:
                    dp[i, j] = match_score
                    bt[i, j] = 1
                elif skip_src >= skip_tgt:
                    dp[i, j] = skip_src
                    bt[i, j] = 2
                else:
                    dp[i, j] = skip_tgt
                    bt[i, j] = 3

        # Backtrack
        matched: dict[int, tuple[int | None, float]] = {i: (None, 0.0) for i in range(src_n)}
        i, j = src_n, tgt_n
        while i > 0 or j > 0:
            move = bt[i, j]
            if move == 1 and i > 0 and j > 0:
                score = float(sim[i - 1, j - 1])
                if score >= min_confidence:
                    matched[i - 1] = (j - 1, score)
                else:
                    matched[i - 1] = (None, score)
                i -= 1
                j -= 1
            elif move == 2 and i > 0:
                i -= 1
            else:
                j -= 1

        entries = [
            PageMappingEntry(
                source_page=idx,
                target_page=matched[idx][0],
                confidence=round(matched[idx][1], 3),
                method="auto" if matched[idx][0] is not None else "unmapped",
            )
            for idx in range(src_n)
        ]
        return PageMapping(
            entries=entries,
            source_page_count=src_n,
            target_page_count=tgt_n,
        )
    finally:
        src_doc.close()
        tgt_doc.close()


def _render_page_gray(doc: fitz.Document, page_index: int, dpi: int = 100) -> np.ndarray:
    page = doc[page_index]
    zoom = dpi / 72.0
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY, alpha=False)
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width).copy()


def _content_bbox_norm(gray: np.ndarray) -> tuple[float, float, float, float] | None:
    """Return normalized ``(u0, v0, u1, v1)`` bounding box of non-white ink content."""
    h, w = gray.shape
    if h == 0 or w == 0:
        return None
    binary = (gray < 245).astype(np.uint8)
    ys, xs = np.where(binary > 0)
    if len(xs) < 8:
        return None
    u0 = float(xs.min()) / float(w)
    u1 = float(xs.max() + 1) / float(w)
    v0 = float(ys.min()) / float(h)
    v1 = float(ys.max() + 1) / float(h)
    if (u1 - u0) < 0.02 or (v1 - v0) < 0.02:
        return None
    return u0, v0, u1, v1


def estimate_content_transform(
    src_doc: fitz.Document,
    tgt_doc: fitz.Document,
    src_idx: int,
    tgt_idx: int,
    *,
    dpi: int = 100,
) -> VisualTransform:
    """Estimate affine scale+translation in normalized visual coords from content."""
    src_gray = _render_page_gray(src_doc, src_idx, dpi=dpi)
    tgt_gray = _render_page_gray(tgt_doc, tgt_idx, dpi=dpi)

    src_bbox = _content_bbox_norm(src_gray)
    tgt_bbox = _content_bbox_norm(tgt_gray)
    if src_bbox is None or tgt_bbox is None:
        return VisualTransform(1.0, 1.0, 0.0, 0.0, quality=0.0)

    su0, sv0, su1, sv1 = src_bbox
    tu0, tv0, tu1, tv1 = tgt_bbox

    sx = (tu1 - tu0) / max(su1 - su0, 1e-4)
    sy = (tv1 - tv0) / max(sv1 - sv0, 1e-4)
    # Guard against wild aspect distortion from noise
    sx = float(np.clip(sx, 0.5, 2.0))
    sy = float(np.clip(sy, 0.5, 2.0))
    tx = tu0 - sx * su0
    ty = tv0 - sy * sv0

    # Refine translation with phase correlation on inverted ink images
    th, tw = tgt_gray.shape
    sh, sw = src_gray.shape
    M = np.array(
        [
            [sx * (tw / max(sw, 1)), 0.0, tx * tw],
            [0.0, sy * (th / max(sh, 1)), ty * th],
        ],
        dtype=np.float32,
    )
    src_inv = (255.0 - src_gray.astype(np.float32)) / 255.0
    tgt_inv = (255.0 - tgt_gray.astype(np.float32)) / 255.0
    warped = cv2.warpAffine(
        src_inv,
        M,
        (tw, th),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0.0,
    )

    quality = 0.65
    try:
        hann = cv2.createHanningWindow((tw, th), cv2.CV_32F)
        shift, response = cv2.phaseCorrelate(warped, tgt_inv, hann)
        dx_px, dy_px = float(shift[0]), float(shift[1])
        # Apply small residual shift only if correlation response is decent and shift is plausible
        if response > 0.15 and abs(dx_px) < tw * 0.15 and abs(dy_px) < th * 0.15:
            tx += dx_px / float(max(tw, 1))
            ty += dy_px / float(max(th, 1))
            quality = float(min(1.0, max(0.5, response + 0.4)))
    except cv2.error:
        pass

    return VisualTransform(
        sx=round(sx, 6),
        sy=round(sy, 6),
        tx=round(tx, 6),
        ty=round(ty, 6),
        quality=round(quality, 3),
    )
