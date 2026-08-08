"""Oracle backend - the device's own element tree (NOT vision).

On the simulator this is the layout ground truth; on a real AAOS device it is
`adb exec-out uiautomator dump` served by the gateway. Legitimate uses:
  1. auto-labeling the RT-DETR training set (vision/tools/autolabel.py);
  2. dev fallback so the pipeline runs end-to-end before the model is trained;
  3. evaluation reference (mAP / click-accuracy ground truth).
Every element it emits is stamped source="oracle" so logs, reports and judges
can always tell when perception was NOT vision-based.
"""
from __future__ import annotations

from typing import Any

from vision.device import DeviceClient
from vision.types import element


def detect(device: DeviceClient | None) -> list[dict[str, Any]]:
    if device is None:
        raise RuntimeError("oracle backend needs a device client")
    els: list[dict[str, Any]] = []
    for i, raw in enumerate(device.elements()):
        els.append(element(
            i,
            str(raw.get("type", "button")),
            str(raw.get("text", "")),
            [int(v) for v in raw.get("bbox", [0, 0, 0, 0])],
            1.0,
            source="oracle",
            key=raw.get("id"),
            state=raw.get("state"),
            text_source="oracle" if raw.get("text") else "none",
        ))
    return els
