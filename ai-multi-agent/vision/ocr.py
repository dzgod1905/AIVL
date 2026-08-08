"""Text attachment: give detected boxes their semantic labels.

The detector answers "WHERE is something clickable"; OCR answers "WHAT does it
say". The planner needs both ("bat AC" must map to the toggle whose label reads
"AC"). Backend ladder (VISION_OCR env / per-step config):

    paddle     PaddleOCR (PP-OCR). Best accuracy on UI text; heavy install.
    tesseract  pytesseract. Weaker on small/stylized text but a tiny install.
    oracle     copy labels from the device element tree by box overlap. NOT
               vision - dev fallback only, stamped text_source="oracle".
    off        leave texts empty (pure-detection experiments).

"auto" tries paddle -> tesseract -> oracle. Whatever ran is reported in meta
and per-element text_source, keeping the perception story honest.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

from PIL import Image

from shared import config as cfg
from vision.types import iou as _iou

log = logging.getLogger("vision.ocr")

_paddle_lock = threading.Lock()
_paddle = None


def attach_text(
    image: Image.Image,
    elements: list[dict[str, Any]],
    mode: str = "",
    oracle_elements: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fill element["text"] in place. Returns (elements, meta{backend,latency_ms})."""
    mode = (mode or cfg.VISION_OCR or "auto").strip().lower()
    order = [mode] if mode != "auto" else ["paddle", "tesseract", "oracle"]

    t0 = time.perf_counter()
    for backend in order:
        try:
            if backend == "off":
                return elements, {"backend": "off", "latency_ms": 0.0}
            if backend == "paddle":
                words = _run_paddle(image)
            elif backend == "tesseract":
                words = _run_tesseract(image)
            elif backend == "oracle":
                _from_oracle(elements, oracle_elements or [])
                return elements, {
                    "backend": "oracle",
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}
            else:
                raise ValueError(f"unknown ocr backend: {backend}")
            _assign_words(elements, words)
            return elements, {"backend": backend,
                              "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}
        except Exception as exc:
            log.info("ocr %s failed -> next: %s", backend, exc)
    return elements, {"backend": "none",
                      "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}


# ---- backends -------------------------------------------------------------

def _run_paddle(image: Image.Image) -> list[dict[str, Any]]:
    """PaddleOCR full-image pass -> [{text, bbox=[x,y,w,h], conf}]."""
    import numpy as np

    global _paddle
    with _paddle_lock:
        if _paddle is None:
            from paddleocr import PaddleOCR
            _paddle = PaddleOCR(use_angle_cls=False, lang="en", show_log=False)
    result = _paddle.ocr(np.array(image.convert("RGB")), cls=False)
    words: list[dict[str, Any]] = []
    for page in result or []:
        for line in page or []:
            quad, (text, conf) = line[0], line[1]
            xs = [p[0] for p in quad]
            ys = [p[1] for p in quad]
            x, y = int(min(xs)), int(min(ys))
            words.append({"text": str(text), "conf": float(conf),
                          "bbox": [x, y, int(max(xs)) - x, int(max(ys)) - y]})
    return words


def _run_tesseract(image: Image.Image) -> list[dict[str, Any]]:
    import pytesseract

    data = pytesseract.image_to_data(image, output_type=pytesseract.Output.DICT)
    words: list[dict[str, Any]] = []
    for i, text in enumerate(data["text"]):
        text = (text or "").strip()
        conf = float(data["conf"][i])
        if not text or conf < 40:
            continue
        words.append({"text": text, "conf": conf / 100.0,
                      "bbox": [data["left"][i], data["top"][i],
                               data["width"][i], data["height"][i]]})
    return words


def _from_oracle(elements: list[dict[str, Any]],
                 oracle_elements: list[dict[str, Any]]) -> None:
    """Copy labels from overlapping ground-truth elements.

    Match = IoU OR containment (detected text boxes hug the glyphs while
    oracle boxes include padding, so pure IoU under-matches; a detected box
    mostly inside an oracle box is the same element)."""
    for el in elements:
        if el.get("text"):
            continue
        best, best_key = None, (0.25, 0.0)
        for oe in oracle_elements:
            obox = oe.get("bbox", [0, 0, 0, 0])
            score = max(_iou(el["bbox"], obox), _containment(el["bbox"], obox))
            # tie-break on the SMALLEST oracle box: a text blob inside a card
            # should take the label's text, not the card's
            key = (score, -(obox[2] * obox[3] or 1))
            if key > best_key:
                best, best_key = oe, key
        if best is not None:
            if best.get("text"):
                el["text"] = str(best["text"])
                el["text_source"] = "oracle"
            if best.get("state") is not None and el.get("state") is None:
                el["state"] = best["state"]
            if best.get("id") and not el.get("key"):
                el["key"] = best["id"]


# ---- word -> element assignment -------------------------------------------

def _assign_words(elements: list[dict[str, Any]], words: list[dict[str, Any]]) -> None:
    """Attach each OCR word to the smallest element containing its center;
    words that land in no element are attached to the nearest element within
    60px (labels often sit just outside a toggle's box)."""
    for w in sorted(words, key=lambda w: (w["bbox"][1], w["bbox"][0])):
        wx = w["bbox"][0] + w["bbox"][2] // 2
        wy = w["bbox"][1] + w["bbox"][3] // 2
        holder = None
        holder_area = None
        for el in elements:
            x, y, bw, bh = el["bbox"]
            if x <= wx <= x + bw and y <= wy <= y + bh:
                area = bw * bh
                if holder_area is None or area < holder_area:
                    holder, holder_area = el, area
        if holder is None:
            best_d = 60.0
            for el in elements:
                cx, cy = el["center"]
                d = ((cx - wx) ** 2 + (cy - wy) ** 2) ** 0.5
                if d < best_d:
                    holder, best_d = el, d
        if holder is not None:
            holder["text"] = (holder["text"] + " " + w["text"]).strip() \
                if holder.get("text") else w["text"]
            holder["text_source"] = "ocr"


def _containment(det: list[int], oracle: list[int]) -> float:
    """How much of the detected box lies inside the oracle box (0..1).
    Guarded against giant containers swallowing tiny blobs (> 12x area)."""
    dx, dy, dw, dh = det
    ox, oy, ow, oh = oracle
    det_area = dw * dh
    if det_area == 0 or ow * oh > 12 * det_area:
        return 0.0
    ix = max(0, min(dx + dw, ox + ow) - max(dx, ox))
    iy = max(0, min(dy + dh, oy + oh) - max(dy, oy))
    return (ix * iy) / det_area
