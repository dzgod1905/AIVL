"""Execution agent: turn a validated PlanAction into device gateway calls.

Deliberately dumb: no reasoning here (AI decides, automation executes - the
TEX split). Everything it does is recorded with the adb-equivalent command
string, so the execution log reads like a device transcript:

    input tap 595 456        (x2)
    input text "FPT Tower"
    input swipe 640 480 640 280 300
"""
from __future__ import annotations

import time
from typing import Any

from vision.device import DeviceClient
from vision.types import PlanAction

# pause between repeated taps: lets the UI apply each increment (a temperature
# stepper that swallows events under fast tapping would corrupt `repeat` math)
_REPEAT_GAP_S = 0.12


def execute(device: DeviceClient, action: PlanAction,
            elements: list[dict[str, Any]]) -> dict[str, Any]:
    """Returns an execution record: {action, target?, commands[], results[]}."""
    rec: dict[str, Any] = {"action": action.action, "commands": [], "results": []}

    if action.action in ("VERIFY", "DONE"):
        rec["commands"].append("(no device action)")
        return rec

    if action.action == "WAIT":
        ms = int(float(action.value or "500"))
        time.sleep(ms / 1000)
        rec["commands"].append(f"sleep {ms}ms")
        return rec

    if action.action == "SWIPE":
        st = device.state()
        w, h = int(st.get("width", 1280)), int(st.get("height", 800))
        cx, cy = w // 2, h // 2
        span_y, span_x = int(h * 0.25), int(w * 0.25)
        coords = {
            "up": (cx, cy + span_y, cx, cy - span_y),
            "down": (cx, cy - span_y, cx, cy + span_y),
            "left": (cx + span_x, cy, cx - span_x, cy),
            "right": (cx - span_x, cy, cx + span_x, cy),
        }[action.swipe_direction or "down"]
        res = device.swipe(*coords, duration_ms=300)
        rec["commands"].append("input swipe %d %d %d %d 300" % coords)
        rec["results"].append(res)
        return rec

    # CLICK / INPUT need the grounded element
    target = next((e for e in elements
                   if e["element_id"] == action.target_element_id), None)
    if target is None:  # guarded upstream; belt-and-braces here
        raise ValueError(f"element id {action.target_element_id} not in current list")
    cx, cy = target["center"]
    rec["target"] = {"element_id": target["element_id"], "type": target["type"],
                     "text": target.get("text", ""), "center": [cx, cy],
                     "bbox": target["bbox"], "source": target.get("source")}

    if action.action == "CLICK":
        for i in range(action.repeat):
            rec["results"].append(device.tap(cx, cy))
            if i < action.repeat - 1:
                time.sleep(_REPEAT_GAP_S)
        suffix = f"    (x{action.repeat})" if action.repeat > 1 else ""
        rec["commands"].append(f"input tap {cx} {cy}{suffix}")
        return _flag_rejections(rec)

    if action.action == "INPUT":
        rec["results"].append(device.tap(cx, cy))          # focus the field
        time.sleep(_REPEAT_GAP_S)
        rec["results"].append(device.input_text(action.value or ""))
        rec["commands"].append(f"input tap {cx} {cy}")
        rec["commands"].append(f'input text "{action.value}"')
        return _flag_rejections(rec)

    raise ValueError(f"unsupported action: {action.action}")


def _flag_rejections(rec: dict[str, Any]) -> dict[str, Any]:
    """The gateway can refuse an action (ok:false, e.g. typing with no focused
    field). The transcript must say so - verification will fail anyway, but
    'device rejected: ...' is the honest root cause, not a silent success."""
    errors = [str(r.get("error") or "rejected")
              for r in rec["results"]
              if isinstance(r, dict) and r.get("ok") is False]
    if errors:
        rec["device_rejected"] = errors
    return rec
