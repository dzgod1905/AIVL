# Design documents — Vision-Based UI Navigation Agent

Bộ tài liệu thiết kế theo chuẩn AD/DD: một Architecture Design tổng thể và
một Detailed Design cho từng chức năng. Đọc AD trước; mỗi DD tự đứng được khi
thuyết trình sâu về một chức năng.

| Tài liệu | Chức năng | Code chính |
|---|---|---|
| [ad.md](ad.md) | Architecture Design: bối cảnh, ADR, sơ đồ container, luồng E2E, mô hình dữ liệu, chất lượng | (toàn hệ) |
| [dd-01-device-gateway.md](dd-01-device-gateway.md) | Device gateway: contract /device/*, simulator AAOS, backend ADB | `automation-server/` |
| [dd-02-detection.md](dd-02-detection.md) | Element detection: thang backend rtdetr / heuristic / oracle | `vision/detect/` |
| [dd-03-ocr-som.md](dd-03-ocr-som.md) | OCR + Set-of-Marks | `vision/ocr.py`, `vision/som.py` |
| [dd-04-parser.md](dd-04-parser.md) | Test case parser (NL → steps) | `vision/parser_nl.py`, `node/vision/tc_parser.py` |
| [dd-05-planner.md](dd-05-planner.md) | Planner: LLM + rules + guardrails | `vision/planner.py`, `vision/llm.py` |
| [dd-06-executor.md](dd-06-executor.md) | Executor: PlanAction → lệnh thiết bị | `vision/executor.py` |
| [dd-07-verifier.md](dd-07-verifier.md) | Verifier: diff + text + VHAL | `vision/verifier.py` |
| [dd-08-self-healing.md](dd-08-self-healing.md) | Self-healing 4 tầng | `vision/healer.py` |
| [dd-09-navigator.md](dd-09-navigator.md) | Vòng lặp navigation + chaos + metrics | `vision/navigator.py`, `node/vision/ui_navigator.py` |
| [dd-10-reporter.md](dd-10-reporter.md) | Report agent: 4 output BTC | `vision/reporter.py`, `node/vision/report_generator.py` |
| [dd-11-web-integration.md](dd-11-web-integration.md) | Tích hợp nền tảng workflow + web UX | `node/registry.py`, `orchestrator/app.py`, `web/src/` |
| [dd-12-detr-track.md](dd-12-detr-track.md) | DETR track: autolabel → train → eval | `vision/tools/` |
