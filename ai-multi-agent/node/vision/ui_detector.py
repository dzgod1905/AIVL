"""UI Detector unit (category: vision) - standalone perception demo.

Captures the current device screen and runs the full perception stack once:
detect (RT-DETR / heuristic CV / oracle) -> OCR -> Set-of-Marks. Returns the
structured element list plus the annotated SoM image.

Use it in a 1-step workflow to show judges exactly "what the agent's eye sees"
(element boxes, labels, confidences, which backend ran, latency) - the element
detection accuracy criterion, isolated from planning/execution.
"""
from __future__ import annotations

import os
from typing import Any

from shared.celery_app import celery_app
from node.base import run_step
from vision import artifacts
from vision.detect import detect_elements
from vision.device import DeviceClient, DeviceError
from vision.ocr import attach_text
from vision.som import assign_marks, draw_som

NAME = "ui_detector"

SPEC = {
    "id": NAME,
    "name": "UI Element Detector",
    "category": "vision",
    "description": "Capture the device screen and detect UI elements "
                   "(detector + OCR + Set-of-Marks). Perception-only demo.",
    "outputSchema": {"type": "object", "additionalProperties": True},
    "defaults": {"timeoutSec": 120, "maxAttempts": 1},
    "params": [
        {
            "key": "detector",
            "label": "Detector backend",
            "type": "enum",
            "options": ["auto", "rtdetr", "heuristic", "oracle"],
            "default": "auto",
            "required": True,
            "description": "auto tries rtdetr -> heuristic -> oracle and reports "
                           "which one ran.",
        },
        {
            "key": "ocr",
            "label": "OCR backend",
            "type": "enum",
            "options": ["auto", "paddle", "tesseract", "oracle", "off"],
            "default": "auto",
            "description": "Where element labels come from.",
        },
    ],
}


def _build_output(input_obj: dict[str, Any], conf: dict[str, Any], attempt: int) -> dict[str, Any]:
    device = DeviceClient()
    try:
        image = device.screenshot()
    except DeviceError as exc:
        return {"error": f"device gateway unreachable: {exc}", "elements": []}

    elements, det_meta = detect_elements(image, device,
                                         str(conf.get("detector", "auto")))
    ocr_mode = str(conf.get("ocr", "auto"))
    oracle_els = None
    if det_meta["backend"] != "oracle" and ocr_mode != "off":
        try:
            oracle_els = device.elements()
        except DeviceError:
            oracle_els = None
    elements, ocr_meta = attach_text(image, elements, ocr_mode, oracle_els)
    elements = assign_marks(elements)

    run_dir = artifacts.new_run_dir(prefix="detect")
    shot = artifacts.save_png(image, run_dir, "screen")
    som_img = draw_som(image, elements)
    som_path = artifacts.save_png(som_img, run_dir, "screen_som")
    device.close()

    return {
        "element_count": len(elements),
        "elements": elements,
        "detector": det_meta,
        "ocr": ocr_meta,
        "screenshot": shot,
        "som_image": som_path,
        "som_thumb_b64": artifacts.thumb_b64(som_img, width=480),
        "artifacts_dir": run_dir,
        "run_name": os.path.basename(run_dir),
    }


@celery_app.task(name="node.ui_detector")
def run(payload: dict[str, Any]) -> dict[str, Any]:
    return run_step(NAME, payload, _build_output, always_done=True)
