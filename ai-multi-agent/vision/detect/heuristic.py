"""Heuristic UI element detector - classical CV, no learned weights.

Purpose: a genuinely vision-based perception path that runs anywhere (no GPU,
no checkpoint download) for development and as self-healing backup for the
RT-DETR model. Three complementary cues are fused, because no single one
covers both day and night themes (measured on the AAOS sim: threshold-only
scored 47% recall; the fusion scores ~90%):

  1. Canny edges  -> outlined widgets (cards, buttons, input fields) whose
                     FILL barely differs from the background (day theme).
  2. Saturation   -> accent-colored fills (active toggles, primary tabs) that
                     edges under-segment.
  3. Adaptive threshold (both polarities) -> text blocks and high-contrast
                     glyphs (night theme).

Boxes are deduplicated (IoU + containment), then classed by geometry/position.
Known limits (stated honestly in the report): no semantics, dense layouts can
merge, labels come from OCR afterwards. Exactly the gap the fine-tuned RT-DETR
closes - this backend is the floor, not the ceiling.
"""
from __future__ import annotations

from typing import Any

from PIL import Image

from vision.types import element, iou as _iou

# geometry filters (pixels at 1280-wide; scaled by actual width)
MIN_W, MIN_H = 30, 20
MAX_W_FRAC, MAX_H_FRAC = 0.75, 0.45


def detect(image: Image.Image) -> list[dict[str, Any]]:
    try:
        import cv2
        import numpy as np
    except ImportError as exc:  # cv2 optional -> detect ladder falls through
        raise RuntimeError("opencv-python-headless not installed") from exc

    img = np.array(image.convert("RGB"))[:, :, ::-1].copy()  # RGB -> BGR
    h_img, w_img = img.shape[:2]
    scale = w_img / 1280
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    boxes: list[tuple[int, int, int, int]] = []

    def keep(x: int, y: int, w: int, h: int) -> bool:
        return (w >= MIN_W * scale and h >= MIN_H * scale
                and w <= w_img * MAX_W_FRAC and h <= h_img * MAX_H_FRAC)

    # -- cue 1: edge structure (outlined widgets, low-contrast cards) --------
    edges = cv2.Canny(gray, 40, 130)
    edges = cv2.dilate(edges, cv2.getStructuringElement(cv2.MORPH_RECT, (7, 5)))
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE,
                             cv2.getStructuringElement(cv2.MORPH_RECT, (15, 9)))
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL,
                                   cv2.CHAIN_APPROX_SIMPLE)
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        if keep(x, y, w, h):
            boxes.append((x, y, w, h))

    # -- cue 2: saturated fills (accent buttons/toggles) ---------------------
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    sat = cv2.threshold(hsv[:, :, 1], 60, 255, cv2.THRESH_BINARY)[1]
    sat = cv2.morphologyEx(sat, cv2.MORPH_CLOSE,
                           cv2.getStructuringElement(cv2.MORPH_RECT, (9, 7)))
    n, _, stats, _ = cv2.connectedComponentsWithStats(sat, connectivity=8)
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if keep(x, y, w, h) and area / float(w * h) >= 0.3:
            boxes.append((int(x), int(y), int(w), int(h)))

    # -- cue 3: adaptive threshold, both polarities (text/glyph blobs) -------
    for thr_type in (cv2.THRESH_BINARY, cv2.THRESH_BINARY_INV):
        binary = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                                       thr_type, 31, 8)
        closed = cv2.morphologyEx(binary, cv2.MORPH_CLOSE,
                                  cv2.getStructuringElement(cv2.MORPH_RECT, (13, 7)))
        n, _, stats, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)
        for i in range(1, n):
            x, y, w, h, area = stats[i]
            if keep(x, y, w, h) and area / float(w * h) >= 0.15:
                boxes.append((int(x), int(y), int(w), int(h)))

    # -- extra pass: bottom navigation band ----------------------------------
    # A row of tab labels closes into one full-width blob with the kernels
    # above (then dies on MAX_W_FRAC). Re-segment the band with a small kernel
    # so each tab label stays its own component.
    band_y = int(h_img * 0.86)
    band = gray[band_y:, :]
    band_edges = cv2.Canny(band, 40, 130)
    band_edges = cv2.morphologyEx(
        band_edges, cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_RECT, (9, 5)))
    contours, _ = cv2.findContours(band_edges, cv2.RETR_EXTERNAL,
                                   cv2.CHAIN_APPROX_SIMPLE)
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        if w >= MIN_W * scale and h >= 16 * scale and w <= w_img * 0.3:
            boxes.append((x, band_y + y, w, h))

    boxes = _dedup(boxes)
    els: list[dict[str, Any]] = []
    for i, (x, y, w, h) in enumerate(boxes):
        etype = _guess_type(x, y, w, h, w_img, h_img)
        conf = 0.55 + min(0.3, (w * h) / (w_img * h_img) * 4)  # bigger = steadier
        els.append(element(i, etype, "", [x, y, w, h], conf, source="heuristic"))
    return els


def _contains(outer: tuple[int, int, int, int], inner: tuple[int, int, int, int]) -> bool:
    ox, oy, ow, oh = outer
    ix, iy, iw, ih = inner
    return ox <= ix and oy <= iy and ix + iw <= ox + ow and iy + ih <= oy + oh


def _dedup(boxes: list[tuple[int, int, int, int]]) -> list[tuple[int, int, int, int]]:
    """Merge duplicates across the three cues: drop any box with IoU > 0.55
    against a larger kept box, and boxes fully nested inside a kept box that is
    not more than 4x bigger (keeps card + its inner toggle, drops the text blob
    duplicated inside a button)."""
    boxes = sorted(set(boxes), key=lambda b: b[2] * b[3], reverse=True)
    kept: list[tuple[int, int, int, int]] = []
    for b in boxes:
        drop = False
        for k in kept:
            if _iou(k, b) > 0.55:
                drop = True
                break
            if _contains(k, b) and (k[2] * k[3]) < 4 * (b[2] * b[3]):
                drop = True
                break
        if not drop:
            kept.append(b)
    return kept


def _guess_type(x: int, y: int, w: int, h: int, w_img: int, h_img: int) -> str:
    """Coarse class from geometry + position. The RT-DETR backend replaces this
    with learned classes; here it only has to be good enough for the planner's
    type priors."""
    if y > h_img * 0.86:
        return "tab"            # bottom navigation bar region
    aspect = w / max(1, h)
    if 1.7 <= aspect <= 3.2 and h <= h_img * 0.12:
        return "toggle"
    if aspect > 4.5:
        return "list_item" if h > h_img * 0.07 else "text"
    if aspect < 1.5 and w < w_img * 0.12:
        return "button"
    return "button"
