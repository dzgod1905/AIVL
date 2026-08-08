# TEX — Vision-Based UI Navigation Agent

AI Agent nhìn màn hình HMI ô tô như con người: mô tả test case bằng ngôn ngữ
tự nhiên (Việt/Anh), agent tự **nhìn → hiểu → bấm → xác minh** xuống tận tín
hiệu xe (VHAL), tự phục hồi khi giao diện thay đổi, và sinh báo cáo evidence
đầy đủ. Bài dự thi FPT AI Automotive Hackathon 2026 — Challenge #7.

Kiến trúc: **detection-first + LLM reasoning** (kiểu OmniParser) — detector
chuyên biệt (RT-DETR track) định vị, LLM/rules chỉ chọn phần tử theo số
Set-of-Marks, không bao giờ sinh tọa độ.

## Cấu trúc repo

```
ai-multi-agent/          # AI side: orchestrator + agents (Python)
  orchestrator/          #   FastAPI /runs /catalog /events /artifacts + engine tuần tự
  node/                  #   các unit workflow tự mô tả (SPEC), 1 dòng đăng ký/unit
    ai_agent/ parser/    #     unit nền tảng (prompt runner, excel reader)
    vision/              #     4 unit thi: tc_parser, ui_detector, ui_navigator, report_generator
  vision/                #   thư viện lõi vision agent (không phụ thuộc framework)
    detect/              #     thang detector: rtdetr | heuristic (3-cue CV) | oracle
    perception.py        #     1 pass: detect -> OCR -> Set-of-Marks
    planner.py           #     LLM + rule engine + guardrails (tiếng Việt không dấu)
    executor.py          #     PlanAction -> lệnh gateway (log lệnh adb tương đương)
    verifier.py          #     3 lớp: pixel diff + expected text + VHAL signal
    healer.py            #     self-healing 4 tầng (T1 re-detect ... T4 re-plan)
    navigator.py         #     vòng lặp per-step + chaos hook + metrics + evidence
    reporter.py          #     4 output BTC: execution log, outcome, capture, report.html
    tools/               #     DETR track: autolabel COCO -> train RT-DETR -> eval mAP
  tests/                 #   30 unit test lõi quyết định
automation-server/       # Device gateway (contract /device/* là ranh giới tích hợp)
  simulator.py           #   SimAAOS: digital twin AAOS (demo không cần hardware)
  adb_device.py          #   backend thiết bị thật/HU qua adb (hardened)
  preflight.py           #   kiểm tra chuỗi adb trước demo (PASS/FAIL table)
  tests/                 #   14 test gateway
web/                     # Next.js: builder + session chat (SSE live, vision result cards)
docs/                    # tài liệu: xem docs/README.md
  design/                #   AD + 12 DD (thiết kế chi tiết từng chức năng)
  presentation/          #   slide thuyết trình (mở slides.html bằng browser)
contracts/openapi.yaml   # hợp đồng catalog/invoke dùng chung
```

## Chạy demo nhanh nhất (simulator, không cần GPU/API key/thiết bị)

```powershell
# 0. Cài dependencies Python (một lần; Python 3.11+)
py -3.12 -m pip install fastapi "uvicorn[standard]" celery redis httpx pydantic openpyxl pillow numpy opencv-python-headless

# Terminal 1 - device gateway (simulator AAOS)
cd automation-server
py -3.12 -m uvicorn main:app --port 8002

# Terminal 2 - orchestrator (eager mode, không cần Redis)
cd ai-multi-agent
$env:PYTHONPATH = (Get-Location).Path; $env:CELERY_EAGER = "1"
py -3.12 -m uvicorn orchestrator.app:app --port 8001

# Terminal 3 - web (cần web/.env với DATABASE_URL = Neon Postgres, xem web/.env.example)
cd web
npm install; npm run db:push; npm run db:seed
npm run dev          # http://localhost:3000
```

Mở workflow **"Vision UI Navigation (AAOS)"**, gõ:

> Mo Climate, bat AC, dat nhiet do ghe lai 20 do, sau do mo Settings, bat Bluetooth

Chat hiển thị tiến độ realtime từng bước, badge kết quả, thumbnail, và nút
**Open full report** (report.html đầy đủ screenshot evidence). Demo
self-healing: workflow **"Vision Self-Healing Demo (theme flip)"**.

## Chạy trên thiết bị Android thật / Head Unit

```powershell
cd automation-server
py -3.12 preflight.py                       # PASS/FAIL chuỗi adb
$env:DEVICE_BACKEND = "adb"
py -3.12 -m uvicorn main:app --port 8002    # AI side không đổi gì
```

Chi tiết + troubleshooting: [docs/device-runbook.md](docs/device-runbook.md).

## Kiểm thử

```powershell
cd ai-multi-agent;      py -3.12 -m pytest tests -q     # 30 tests (lõi vision)
cd automation-server;   py -3.12 -m pytest tests -q     # 17 tests (gateway)
```

## Tài liệu

| Bắt đầu từ | Nội dung |
|---|---|
| [docs/vision-agent.md](docs/vision-agent.md) | Kiến trúc + cách chạy + ánh xạ tiêu chí BTC |
| [docs/design/](docs/design/README.md) | AD (Architecture Design) + 12 DD từng chức năng |
| [docs/vision-handbook.md](docs/vision-handbook.md) | Kiến thức CV cơ bản → chuyên sâu, map vào code |
| [docs/vision-presentation.md](docs/vision-presentation.md) | Kịch bản pitch, demo script, Q&A giám khảo |
| [docs/presentation/slides.html](docs/presentation/slides.html) | Slide thuyết trình (mở bằng browser, phím mũi tên) |
| [docs/device-runbook.md](docs/device-runbook.md) | Vận hành thiết bị thật / HU |
| [docs/README.md](docs/README.md) | Toàn bộ tài liệu nền tảng (flow, security, deployment...) |
