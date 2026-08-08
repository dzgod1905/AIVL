"""Element detection - the perception layer, with swappable backends.

Backend ladder (VISION_DETECTOR env / per-step config):
    rtdetr     fine-tuned RT-DETR (the team's own model - the DETR track).
               Needs torch+transformers and a checkpoint; heavy, most accurate.
    heuristic  classical CV (OpenCV contour/threshold analysis). Light, no ML
               weights, genuinely vision-based - the default dev backend.
    oracle     the device's accessibility tree (uiautomator / sim ground truth).
               NOT vision; kept only for auto-labeling and as the last fallback
               so a demo never dies. Its use is flagged in every output.

"auto" tries them in that order and reports which one actually ran, so every
run is honest about the perception source (judges can see it in the log).
"""
from __future__ import annotations

import logging
import time
from typing import Any

from PIL import Image

from shared import config as cfg
from vision.device import DeviceClient

log = logging.getLogger("vision.detect")


def detect_elements(
    image: Image.Image,
    device: DeviceClient | None,
    mode: str = "",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run the requested/auto backend on a screenshot.

    Returns (elements, meta) where meta = {backend, latency_ms, note}.
    Elements have no Set-of-Marks ids or text yet - ocr.attach_text and
    som.assign_marks run afterwards.
    """
    mode = (mode or cfg.VISION_DETECTOR or "auto").strip().lower()
    auto = mode == "auto"
    order = ["rtdetr", "heuristic", "oracle"] if auto else [mode]
    notes: list[str] = []

    for backend in order:
        t0 = time.perf_counter()
        try:
            if backend == "rtdetr":
                from vision.detect import rtdetr
                els = rtdetr.detect(image)
            elif backend == "heuristic":
                from vision.detect import heuristic
                els = heuristic.detect(image)
            elif backend == "oracle":
                from vision.detect import oracle
                els = oracle.detect(device)
            else:
                raise ValueError(f"unknown detector backend: {backend}")
            # in auto mode an EMPTY result falls through: a detector that saw
            # nothing on a populated screen must not silently win the ladder
            if auto and not els and backend != order[-1]:
                notes.append(f"{backend}: 0 elements")
                continue
            meta = {
                "backend": backend,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                "note": "; ".join(notes) if notes else "",
            }
            return els, meta
        except Exception as exc:
            notes.append(f"{backend} unavailable ({exc.__class__.__name__}: {exc})")
            log.info("detector %s failed -> next: %s", backend, exc)

    return [], {"backend": "none", "latency_ms": 0.0, "note": "; ".join(notes)}
