"""RT-DETR backend - the team's own fine-tuned detector (the DETR track).

Why RT-DETR and not original DETR or YOLO (short version; full trade-off table
in docs/vision-handbook.md):
  - original DETR needs ~500 COCO epochs to converge - impossible in 3 weeks;
    RT-DETR ships pretrained on HuggingFace and fine-tunes in ~20 epochs.
  - it keeps the DETR family's end-to-end set prediction (no NMS, global
    self-attention context - helps small icons) while matching YOLO speed
    (RT-DETR-R50: 53.1 AP / 108 FPS on COCO, CVPR 2024).

Weights: set RTDETR_MODEL to the fine-tuned checkpoint directory produced by
vision/tools/train_rtdetr.py (trained on the auto-labeled AAOS dataset from
vision/tools/autolabel.py). The empty default disables this backend - the
pretrained COCO checkpoint knows nothing about UI widgets, so silently using
it would produce garbage boxes and hide the real state of the model.
"""
from __future__ import annotations

import logging
import threading
from typing import Any

from PIL import Image

from shared import config as cfg
from vision.types import element

log = logging.getLogger("vision.detect.rtdetr")

_lock = threading.Lock()
_model = None
_processor = None


def _load() -> tuple[Any, Any]:
    """Lazy singleton load (torch import + weights are expensive; workers that
    never use this backend must not pay for it)."""
    global _model, _processor
    with _lock:
        if _model is not None:
            return _model, _processor
        if not cfg.RTDETR_MODEL:
            raise RuntimeError("RTDETR_MODEL is not set (train a checkpoint first)")
        from transformers import AutoImageProcessor, AutoModelForObjectDetection
        _processor = AutoImageProcessor.from_pretrained(cfg.RTDETR_MODEL)
        _model = AutoModelForObjectDetection.from_pretrained(cfg.RTDETR_MODEL)
        _model.eval()
        log.info("RT-DETR loaded from %s", cfg.RTDETR_MODEL)
        return _model, _processor


def detect(image: Image.Image) -> list[dict[str, Any]]:
    import torch

    model, processor = _load()
    inputs = processor(images=image, return_tensors="pt")
    with torch.no_grad():
        outputs = model(**inputs)
    target_size = torch.tensor([(image.height, image.width)])
    results = processor.post_process_object_detection(
        outputs, target_sizes=target_size, threshold=cfg.RTDETR_THRESHOLD)[0]

    id2label = model.config.id2label
    els: list[dict[str, Any]] = []
    for i, (score, label_id, box) in enumerate(
            zip(results["scores"], results["labels"], results["boxes"])):
        x1, y1, x2, y2 = (float(v) for v in box)
        etype = str(id2label.get(int(label_id), "button")).lower()
        els.append(element(i, etype, "",
                           [int(x1), int(y1), int(x2 - x1), int(y2 - y1)],
                           float(score), source="rtdetr"))
    return els
