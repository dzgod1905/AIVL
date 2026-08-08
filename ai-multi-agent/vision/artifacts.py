"""Evidence storage for navigation runs.

Every run gets its own folder under ARTIFACTS_DIR:
    artifacts/nav_20260726_153000_ab12/
        step_01_before.png / step_01_som.png / step_01_after.png ...
        execution_log.json
        report.html / report.md            (written by the Report agent)

Full-resolution PNGs live on disk (the "Visual State Capture" output the
challenge requires); the JSON that flows through the orchestrator only carries
paths + small JPEG thumbnails so step outputs stay light.
"""
from __future__ import annotations

import base64
import io
import json
import os
import time
import uuid
from typing import Any

from PIL import Image

from shared import config as cfg


def base_dir() -> str:
    return os.path.abspath(cfg.ARTIFACTS_DIR)


def new_run_dir(prefix: str = "nav") -> str:
    name = f"{prefix}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}"
    path = os.path.join(base_dir(), name)
    os.makedirs(path, exist_ok=True)
    return path


def save_png(img: Image.Image, run_dir: str, name: str) -> str:
    path = os.path.join(run_dir, f"{name}.png")
    img.save(path, format="PNG")
    return path


def save_json(obj: Any, run_dir: str, name: str) -> str:
    path = os.path.join(run_dir, f"{name}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    return path


def thumb_b64(img: Image.Image, width: int = 240, quality: int = 60) -> str:
    """Small JPEG thumbnail as base64 (safe to embed in step output JSON)."""
    ratio = width / img.width
    small = img.resize((width, max(1, int(img.height * ratio))))
    if small.mode != "RGB":
        small = small.convert("RGB")
    buf = io.BytesIO()
    small.save(buf, format="JPEG", quality=quality)
    return base64.b64encode(buf.getvalue()).decode()


def png_b64(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()
