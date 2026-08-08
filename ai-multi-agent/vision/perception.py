"""One perception pass: screenshot -> marked, labeled element list.

The exact same four-stage sequence (detect -> oracle labels for fallback ->
OCR attach -> Set-of-Marks) is needed before planning, after acting (for
verification), inside healing and in the standalone detector demo - so it
lives once here instead of being copy-pasted at every call site.
"""
from __future__ import annotations

from typing import Any

from PIL import Image

from vision.detect import detect_elements
from vision.device import DeviceClient, DeviceError
from vision.ocr import attach_text
from vision.som import assign_marks


def perceive(
    device: DeviceClient | None,
    image: Image.Image,
    detector_mode: str,
    ocr_mode: str,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Returns (elements with marks+text, detector_meta, ocr_meta)."""
    elements, det_meta = detect_elements(image, device, detector_mode)
    oracle_els = oracle_labels(device, det_meta["backend"], ocr_mode)
    elements, ocr_meta = attach_text(image, elements, ocr_mode, oracle_els)
    return assign_marks(elements), det_meta, ocr_meta


def oracle_labels(
    device: DeviceClient | None, backend: str, ocr_mode: str,
) -> list[dict[str, Any]] | None:
    """Ground-truth labels, fetched only when OCR may need them as fallback
    and the detector itself was not already the oracle."""
    if device is None or backend == "oracle" or ocr_mode == "off":
        return None
    try:
        return device.elements()
    except DeviceError:
        return None
