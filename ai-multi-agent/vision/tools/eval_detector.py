"""Evaluate a detector backend against the auto-labeled dataset.

Produces the numbers the judges are told to look for (criterion 1: element
detection accuracy):
  - AP@0.5 per class + mAP@0.5 (all-point interpolation, self-contained
    implementation - no pycocotools needed for the headline numbers)
  - precision / recall per class at the confidence threshold
  - click accuracy: predicted CENTER falls inside a matching ground-truth box
    (the ScreenSpot grounding metric - what actually matters for tapping)

Usage:
    cd ai-multi-agent
    python -m vision.tools.eval_detector --dataset datasets/aaos --backend heuristic
    RTDETR_MODEL=checkpoints/rtdetr-aaos \
    python -m vision.tools.eval_detector --dataset datasets/aaos --backend rtdetr

Runs offline on the saved images (no device needed). Class-agnostic boxes from
the heuristic backend are evaluated class-agnostically with --agnostic.
"""
from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from typing import Any

from PIL import Image


def main() -> int:
    ap = argparse.ArgumentParser(description="Evaluate a detector backend")
    ap.add_argument("--dataset", default="datasets/aaos")
    ap.add_argument("--split", default="val")
    ap.add_argument("--backend", default="heuristic",
                    choices=["heuristic", "rtdetr"])
    ap.add_argument("--iou", type=float, default=0.5)
    ap.add_argument("--conf", type=float, default=0.3,
                    help="confidence threshold for precision/recall/click")
    ap.add_argument("--agnostic", action="store_true",
                    help="ignore classes (fair mode for the heuristic backend)")
    ap.add_argument("--limit", type=int, default=0, help="max images (0 = all)")
    args = ap.parse_args()

    with open(os.path.join(args.dataset, "annotations", f"{args.split}.json"),
              encoding="utf-8") as f:
        coco = json.load(f)
    cat_name = {c["id"]: c["name"] for c in coco["categories"]}
    gt_by_image: dict[int, list[dict]] = defaultdict(list)
    for a in coco["annotations"]:
        gt_by_image[a["image_id"]].append(a)

    if args.backend == "heuristic":
        from vision.detect import heuristic as backend_mod
        detect = backend_mod.detect
    else:
        from vision.detect import rtdetr as backend_mod
        detect = backend_mod.detect

    images = coco["images"][:args.limit or None]
    print(f"evaluating {args.backend} on {len(images)} {args.split} images "
          f"(IoU>{args.iou}, conf>{args.conf}, agnostic={args.agnostic})")

    # collect predictions
    preds_by_class: dict[Any, list[dict]] = defaultdict(list)
    gts_by_class: dict[Any, int] = defaultdict(int)
    click_hits = 0
    click_total = 0
    for info in images:
        img = Image.open(os.path.join(args.dataset, "images",
                                      info["file_name"])).convert("RGB")
        dets = detect(img)
        gts = gt_by_image.get(info["id"], [])
        for g in gts:
            key = "obj" if args.agnostic else cat_name[g["category_id"]]
            gts_by_class[key] += 1
        for d in dets:
            key = "obj" if args.agnostic else d["type"]
            preds_by_class[key].append(
                {"image_id": info["id"], "bbox": d["bbox"],
                 "score": d["confidence"]})
        # click accuracy: each GT box "found" if some confident prediction's
        # center lands inside it (grounding quality for tapping)
        confident = [d for d in dets if d["confidence"] >= args.conf]
        for g in gts:
            click_total += 1
            if any(_center_in(d["bbox"], g["bbox"]) for d in confident):
                click_hits += 1

    # AP per class
    print(f"\n{'class':<12} {'AP@%.2f' % args.iou:>8} {'prec':>7} {'rec':>7} {'GT':>6}")
    aps = []
    for key, n_gt in sorted(gts_by_class.items()):
        preds = preds_by_class.get(key, [])
        ap_val, prec, rec = _class_metrics(preds, gt_by_image, key, cat_name,
                                           n_gt, args)
        aps.append(ap_val)
        print(f"{str(key):<12} {ap_val:>8.3f} {prec:>7.3f} {rec:>7.3f} {n_gt:>6}")
    if aps:
        print(f"\nmAP@{args.iou}: {sum(aps) / len(aps):.3f}")
    if click_total:
        print(f"click accuracy: {click_hits}/{click_total} "
              f"= {100.0 * click_hits / click_total:.1f}%")
    return 0


def _class_metrics(preds: list[dict], gt_by_image: dict[int, list[dict]],
                   key: Any, cat_name: dict[int, str], n_gt: int,
                   args: argparse.Namespace) -> tuple[float, float, float]:
    """All-point-interpolated AP + precision/recall at the conf threshold."""
    preds = sorted(preds, key=lambda p: -p["score"])
    matched: set[tuple[int, int]] = set()
    tps: list[int] = []
    tp_at_conf = fp_at_conf = 0
    for p in preds:
        gts = [(i, g) for i, g in enumerate(gt_by_image.get(p["image_id"], []))
               if args.agnostic or cat_name[g["category_id"]] == key]
        best_iou, best_idx = 0.0, -1
        for i, g in gts:
            if (p["image_id"], i) in matched:
                continue
            iou = _iou(p["bbox"], g["bbox"])
            if iou > best_iou:
                best_iou, best_idx = iou, i
        tp = 1 if best_iou >= args.iou else 0
        if tp:
            matched.add((p["image_id"], best_idx))
        tps.append(tp)
        if p["score"] >= args.conf:
            tp_at_conf += tp
            fp_at_conf += 1 - tp

    # precision-recall curve -> all-point AP
    ap_val = 0.0
    tp_cum = 0
    prev_recall = 0.0
    for i, tp in enumerate(tps, 1):
        tp_cum += tp
        recall = tp_cum / max(1, n_gt)
        precision = tp_cum / i
        ap_val += precision * (recall - prev_recall)
        prev_recall = recall
    n_conf = tp_at_conf + fp_at_conf
    prec = tp_at_conf / n_conf if n_conf else 0.0
    rec = tp_at_conf / n_gt if n_gt else 0.0
    return ap_val, prec, rec


def _iou(a: list[int], b: list[int]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    union = aw * ah + bw * bh - inter
    return inter / union if union else 0.0


def _center_in(pred_bbox: list[int], gt_bbox: list[int]) -> bool:
    cx = pred_bbox[0] + pred_bbox[2] / 2
    cy = pred_bbox[1] + pred_bbox[3] / 2
    x, y, w, h = gt_bbox
    return x <= cx <= x + w and y <= cy <= y + h


if __name__ == "__main__":
    raise SystemExit(main())
