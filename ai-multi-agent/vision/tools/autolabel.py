"""Auto-label an AAOS UI detection dataset through the device gateway.

The "secret weapon" of the DETR track: the accessibility oracle (simulator
layout / uiautomator on a real device) already knows every element's bbox and
class, so ground truth is FREE. The script random-walks the UI, alternating
themes/layouts for robustness, and writes a COCO-format dataset:

    <out>/images/img_000123.png
    <out>/annotations/train.json      (COCO: images, annotations, categories)
    <out>/annotations/val.json

Usage (gateway running on :8002):
    cd ai-multi-agent
    python -m vision.tools.autolabel --out datasets/aaos --shots 300
    python -m vision.tools.autolabel --out datasets/aaos --shots 1000 \
        --val-ratio 0.15 --theme-every 7 --layout-every 23

Notes:
- On a real device the same oracle is `uiautomator dump`; filter nodes with
  visible-to-user=false and zero-area bounds before trusting them (the sim
  oracle is exact so no filtering is needed here).
- Augmentation beyond theme/layout (blur, brightness, scale) belongs in the
  training pipeline (albumentations, bbox-safe) - do not bake it into the
  dataset.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time

from vision.device import DeviceClient, DeviceError

# fixed taxonomy shared by autolabel -> training -> eval -> runtime detector.
CATEGORIES = ["button", "toggle", "text", "input", "list_item", "tab", "icon"]
CAT_ID = {name: i for i, name in enumerate(CATEGORIES)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="datasets/aaos", help="dataset root dir")
    ap.add_argument("--shots", type=int, default=300, help="screenshots to collect")
    ap.add_argument("--val-ratio", type=float, default=0.15)
    ap.add_argument("--theme-every", type=int, default=7,
                    help="flip day/night every N shots (robustness)")
    ap.add_argument("--layout-every", type=int, default=23,
                    help="flip layout default/shifted every N shots")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    random.seed(args.seed)

    img_dir = os.path.join(args.out, "images")
    ann_dir = os.path.join(args.out, "annotations")
    os.makedirs(img_dir, exist_ok=True)
    os.makedirs(ann_dir, exist_ok=True)

    device = DeviceClient()
    try:
        info = device.state()
    except DeviceError as exc:
        print(f"device gateway unreachable: {exc}", file=sys.stderr)
        return 1
    print(f"collecting {args.shots} shots from backend={info.get('backend')} "
          f"{info.get('width')}x{info.get('height')}")
    device.reset()

    images: list[dict] = []
    annotations: list[dict] = []
    ann_id = 0
    theme = "day"
    layout = "default"

    for shot in range(args.shots):
        if args.theme_every and shot and shot % args.theme_every == 0:
            theme = "night" if theme == "day" else "day"
            device.set_theme(theme)
        if args.layout_every and shot and shot % args.layout_every == 0:
            layout = "shifted" if layout == "default" else "default"
            try:
                device.set_layout(layout)
            except DeviceError:
                pass  # real devices have no layout hook

        img = device.screenshot()
        els = device.elements()
        fname = f"img_{shot:06d}.png"
        img.save(os.path.join(img_dir, fname))
        images.append({"id": shot, "file_name": fname,
                       "width": img.width, "height": img.height})
        for el in els:
            x, y, w, h = el.get("bbox", [0, 0, 0, 0])
            if w <= 0 or h <= 0:
                continue  # zero-area node (uiautomator artifact)
            cat = CAT_ID.get(str(el.get("type", "button")), CAT_ID["button"])
            annotations.append({
                "id": ann_id, "image_id": shot, "category_id": cat,
                "bbox": [x, y, w, h], "area": w * h, "iscrowd": 0,
            })
            ann_id += 1

        _random_walk(device, els)
        if shot % 25 == 0:
            print(f"  {shot}/{args.shots} shots, {ann_id} boxes")
        time.sleep(0.02)

    # split by IMAGE (never by annotation) so val screens are unseen
    ids = [im["id"] for im in images]
    random.shuffle(ids)
    n_val = max(1, int(len(ids) * args.val_ratio))
    val_ids = set(ids[:n_val])
    for split, keep in (("train", lambda i: i not in val_ids),
                        ("val", lambda i: i in val_ids)):
        coco = {
            "info": {"description": "AAOS UI auto-labeled via device gateway",
                     "date_created": time.strftime("%Y-%m-%d")},
            "categories": [{"id": i, "name": n} for n, i in CAT_ID.items()],
            "images": [im for im in images if keep(im["id"])],
            "annotations": [a for a in annotations if keep(a["image_id"])],
        }
        path = os.path.join(ann_dir, f"{split}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(coco, f)
        print(f"{split}: {len(coco['images'])} images, "
              f"{len(coco['annotations'])} boxes -> {path}")
    device.close()
    return 0


def _random_walk(device: DeviceClient, els: list[dict]) -> None:
    """Take one random-ish action to reach a new screen state. Biased toward
    navigation tabs so every screen family gets coverage."""
    tabs = [e for e in els if e.get("type") == "tab"]
    others = [e for e in els if e.get("type") in
              ("button", "toggle", "list_item", "input")]
    pool = tabs if (tabs and random.random() < 0.45) else (others or tabs)
    if not pool:
        return
    el = random.choice(pool)
    x, y, w, h = el["bbox"]
    device.tap(x + w // 2, y + h // 2)


if __name__ == "__main__":
    raise SystemExit(main())
