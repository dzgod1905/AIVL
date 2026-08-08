"""Measure the heuristic detector against the simulator oracle.

The reproducible source of the numbers quoted in the docs/slides ("fusion 3
cue: recall 47% -> ~74% at IoU 0.3, ~90% by click-accuracy"): every screen of
the simulator in both themes, heuristic boxes vs oracle ground truth.

Two metrics per screen and in total:
  - recall@IoU: oracle elements matched by a detection with IoU >= threshold
    (strict; oracle boxes include padding, so text-hugging detections score
    low even when a tap would land correctly)
  - click-recall: oracle elements containing the CENTER of at least one
    detection (the ScreenSpot-style metric that actually predicts tap success)

Usage (gateway running with the sim backend):
    cd ai-multi-agent
    python -m vision.tools.tune_heuristic
    python -m vision.tools.tune_heuristic --iou 0.5
"""
from __future__ import annotations

import argparse
import sys

from vision.detect import heuristic
from vision.device import DeviceClient, DeviceError
from vision.types import iou


def main() -> int:
    ap = argparse.ArgumentParser(description="Heuristic detector vs sim oracle")
    ap.add_argument("--iou", type=float, default=0.3)
    args = ap.parse_args()

    device = DeviceClient()
    try:
        info = device.state()
    except DeviceError as exc:
        print(f"device gateway unreachable: {exc}", file=sys.stderr)
        return 1
    if info.get("backend") != "sim":
        print("this tool measures against the SIM oracle - start the gateway "
              "with DEVICE_BACKEND=sim", file=sys.stderr)
        return 1
    device.reset()

    total_gt = total_iou_hit = total_click_hit = total_pred = 0
    print(f"{'theme':6s} {'screen':10s} {'recall@%.1f' % args.iou:>11} "
          f"{'click':>8} {'preds':>6}")
    for theme in ("day", "night"):
        device.set_theme(theme)
        for screen in ("home", "climate", "media", "settings", "nav"):
            # drive the sim to the target screen via its nav tab
            tab = next((e for e in device.elements()
                        if e["id"] == f"nav_{'nav' if screen == 'nav' else screen}"),
                       None)
            if tab is not None:
                x, y, w, h = tab["bbox"]
                device.tap(x + w // 2, y + h // 2)
            image = device.screenshot()
            dets = heuristic.detect(image)
            gts = device.elements()

            iou_hits = sum(1 for g in gts if any(
                iou(g["bbox"], d["bbox"]) >= args.iou for d in dets))
            click_hits = sum(1 for g in gts if any(
                _center_in(d["bbox"], g["bbox"]) for d in dets))
            total_gt += len(gts)
            total_iou_hit += iou_hits
            total_click_hit += click_hits
            total_pred += len(dets)
            print(f"{theme:6s} {screen:10s} {iou_hits:>5}/{len(gts):<5} "
                  f"{click_hits:>4}/{len(gts):<3} {len(dets):>6}")

    print(f"\nTOTAL  recall@{args.iou}: {total_iou_hit}/{total_gt} "
          f"= {100 * total_iou_hit / total_gt:.0f}%   "
          f"click-recall: {total_click_hit}/{total_gt} "
          f"= {100 * total_click_hit / total_gt:.0f}%   "
          f"predictions: {total_pred}")
    device.close()
    return 0


def _center_in(det_bbox: list[int], gt_bbox: list[int]) -> bool:
    cx = det_bbox[0] + det_bbox[2] / 2
    cy = det_bbox[1] + det_bbox[3] / 2
    x, y, w, h = gt_bbox
    return x <= cx <= x + w and y <= cy <= y + h


if __name__ == "__main__":
    raise SystemExit(main())
