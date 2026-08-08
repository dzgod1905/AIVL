"""DETR-track tooling: dataset auto-labeling, RT-DETR fine-tuning, evaluation.

The pipeline that turns "we use DETR" into reportable numbers:
    autolabel.py      device gateway -> COCO dataset (zero manual labeling)
    train_rtdetr.py   fine-tune PekingU/rtdetr_r50vd on that dataset
    eval_detector.py  mAP@0.5 / precision / recall per class + click accuracy
"""
