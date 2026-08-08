"""Fine-tune RT-DETR on the auto-labeled AAOS dataset.

Needs the `detr` extra (torch, transformers, albumentations): heavy - run on a
GPU box or Colab T4 (~30 min for 20 epochs on ~1-3k images, per the Roboflow
RT-DETR tutorial whose hyperparameters this script follows: lr 5e-5,
warmup 300, max_grad_norm 0.1, weight_decay 1e-4).

Usage:
    cd ai-multi-agent
    pip install -e ".[detr]"
    python -m vision.tools.train_rtdetr --dataset datasets/aaos \
        --out checkpoints/rtdetr-aaos --epochs 20 --batch 8

Then point the runtime at the checkpoint:
    RTDETR_MODEL=checkpoints/rtdetr-aaos

Why these choices (full story in docs/vision-handbook.md):
- PekingU/rtdetr_r50vd: pretrained COCO backbone+decoder on HuggingFace ->
  converges in ~20 epochs vs ~500 for original DETR.
- bbox-safe augmentation (albumentations) simulates theme/brightness/scale
  changes -> directly buys adaptability (judging criterion 3).
- eval each epoch on the held-out val split; keep the best checkpoint.
"""
from __future__ import annotations

import argparse
import json
import os
from typing import Any


def main() -> int:
    ap = argparse.ArgumentParser(description="Fine-tune RT-DETR on a COCO dataset")
    ap.add_argument("--dataset", default="datasets/aaos")
    ap.add_argument("--out", default="checkpoints/rtdetr-aaos")
    ap.add_argument("--model", default="PekingU/rtdetr_r50vd")
    ap.add_argument("--epochs", type=int, default=20)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--lr", type=float, default=5e-5)
    ap.add_argument("--no-augment", action="store_true")
    args = ap.parse_args()

    import torch
    from transformers import (AutoImageProcessor, AutoModelForObjectDetection,
                              Trainer, TrainingArguments)

    processor = AutoImageProcessor.from_pretrained(args.model)

    train_ds = CocoDetection(args.dataset, "train", augment=not args.no_augment)
    val_ds = CocoDetection(args.dataset, "val", augment=False)
    id2label = {i: n for i, n in enumerate(train_ds.categories)}
    print(f"train={len(train_ds)} val={len(val_ds)} classes={list(id2label.values())}")

    model = AutoModelForObjectDetection.from_pretrained(
        args.model,
        id2label=id2label,
        label2id={n: i for i, n in id2label.items()},
        ignore_mismatched_sizes=True,   # replace the 80-class COCO head
    )

    def collate(batch: list[dict[str, Any]]) -> dict[str, Any]:
        images = [b["image"] for b in batch]
        targets = [b["target"] for b in batch]
        enc = processor(images=images, annotations=targets, return_tensors="pt")
        return {"pixel_values": enc["pixel_values"], "labels": enc["labels"]}

    train_args = TrainingArguments(
        output_dir=args.out,
        num_train_epochs=args.epochs,
        per_device_train_batch_size=args.batch,
        per_device_eval_batch_size=args.batch,
        learning_rate=args.lr,
        warmup_steps=300,
        max_grad_norm=0.1,
        weight_decay=1e-4,
        eval_strategy="epoch",
        save_strategy="epoch",
        save_total_limit=2,
        load_best_model_at_end=True,
        metric_for_best_model="eval_loss",
        greater_is_better=False,
        fp16=torch.cuda.is_available(),
        dataloader_num_workers=2,
        remove_unused_columns=False,
        logging_steps=25,
        report_to="none",
    )
    trainer = Trainer(model=model, args=train_args, data_collator=collate,
                      train_dataset=train_ds, eval_dataset=val_ds)
    trainer.train()

    model.save_pretrained(args.out)
    processor.save_pretrained(args.out)
    print(f"\nbest checkpoint saved to {args.out}")
    print(f"enable it at runtime with:  RTDETR_MODEL={args.out}")
    print("then evaluate:  python -m vision.tools.eval_detector "
          f"--dataset {args.dataset} --backend rtdetr")
    return 0


class CocoDetection:
    """Minimal COCO reader feeding the HF processor's expected annotation format
    ({image_id, annotations: [{bbox, category_id, area, iscrowd}]})."""

    def __init__(self, root: str, split: str, augment: bool):
        with open(os.path.join(root, "annotations", f"{split}.json"),
                  encoding="utf-8") as f:
            coco = json.load(f)
        self.root = root
        self.images = coco["images"]
        self.categories = [c["name"] for c in
                           sorted(coco["categories"], key=lambda c: c["id"])]
        self.by_image: dict[int, list[dict]] = {}
        for a in coco["annotations"]:
            self.by_image.setdefault(a["image_id"], []).append(a)
        self.augment = _build_augment() if augment else None

    def __len__(self) -> int:
        return len(self.images)

    def __getitem__(self, idx: int) -> dict[str, Any]:
        from PIL import Image
        info = self.images[idx]
        img = Image.open(os.path.join(self.root, "images",
                                      info["file_name"])).convert("RGB")
        anns = list(self.by_image.get(info["id"], []))
        if self.augment is not None and anns:
            import numpy as np
            out = self.augment(
                image=np.array(img),
                bboxes=[a["bbox"] for a in anns],
                labels=[a["category_id"] for a in anns])
            img = Image.fromarray(out["image"])
            anns = [{"bbox": list(b), "category_id": l,
                     "area": b[2] * b[3], "iscrowd": 0}
                    for b, l in zip(out["bboxes"], out["labels"])]
        return {"image": img,
                "target": {"image_id": info["id"], "annotations": anns}}


def _build_augment():
    """Bbox-safe augmentation: the theme/lighting/scale changes the agent must
    survive at runtime. ALWAYS visualize a few samples before a long training
    run - silent bbox-format bugs are the classic failure here."""
    import albumentations as A
    return A.Compose(
        [
            A.RandomBrightnessContrast(brightness_limit=0.3,
                                       contrast_limit=0.3, p=0.5),
            A.HueSaturationValue(p=0.3),
            A.GaussianBlur(blur_limit=(3, 5), p=0.2),
            A.RandomScale(scale_limit=0.15, p=0.3),
        ],
        bbox_params=A.BboxParams(format="coco", label_fields=["labels"],
                                 min_visibility=0.4),
    )


if __name__ == "__main__":
    raise SystemExit(main())
