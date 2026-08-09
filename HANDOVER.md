# 📋 Handover Document — TEX Vision-Based UI Navigation Agent

> **Người viết**: Thanh NQ (branch `thanhnq`)
> **Ngày**: 2026-08-10
> **Mục đích**: Cho người tiếp nhận nắm trạng thái toàn bộ hệ thống, biết chạy ở đâu, thiếu gì, và làm gì tiếp để nộp BTC.

---

## 1. Tổng Quan Kiến Trúc

```
┌─────────────────────────────────────────────────────────────────┐
│                        WEB (Next.js :3000)                      │
│     Workflow builder, session chat SSE live, report viewer       │
└──────────────────────────┬──────────────────────────────────────┘
                           │ HTTP
┌──────────────────────────▼──────────────────────────────────────┐
│              AI MULTI-AGENT (FastAPI :8001)                      │
│  Orchestrator → tc_parser → ui_navigator → report_generator     │
│                                                                  │
│  ui_navigator bên trong chạy 5 sub-agent:                       │
│  Perceiver → Planner → Executor → Verifier → Healer            │
└──────────────────────────┬──────────────────────────────────────┘
                           │ HTTP /device/*
┌──────────────────────────▼──────────────────────────────────────┐
│            AUTOMATION SERVER (FastAPI :8002)                     │
│  3 backend device (chọn qua DEVICE_BACKEND env):                │
│    sim      → SimAAOS (simulator, không cần HW)                 │
│    adb      → AdbDevice (thiết bị thật qua USB/TCP ADB)        │
│    gateway  → GatewayDevice (proxy HTTP đến ai-test-gateway)    │
└──────────────────────────┬──────────────────────────────────────┘
                           │ HTTP /api/*
┌──────────────────────────▼──────────────────────────────────────┐
│        AI-TEST-GATEWAY (FastAPI :8080, chạy trên CarSky)        │
│  CAN Bus reader (vcan0 + cantools DBC) + Zenoh GPIO publisher   │
│  + ADB controller (adbutils → AAOS VM qua ethernet bridge)     │
│  Deploy: Docker container trong CarSky Room Blueprint            │
└─────────────────────────────────────────────────────────────────┘
```

### Luồng dữ liệu khi chạy 1 test case:

```
User gõ NL / import Excel
    → tc_parser (parse + làm sạch instruction)
    → ui_navigator (vòng lặp per-step):
        1. Perceiver: screenshot → detect elements → OCR → Set-of-Marks
        2. Planner: LLM/rules chọn element_id + action
        3. Executor: POST /device/tap hoặc /swipe hoặc /text
        4. Verifier: pixel diff + OCR text check + VHAL signal
        5. Healer: nếu fail → 4 tầng recovery
    → report_generator: sinh Execution Log + Outcome + Screenshots + report.html
```

---

## 2. Cấu Trúc Thư Mục (Chỉ File Quan Trọng)

### ai-multi-agent/

| File | Vai trò |
|:---|:---|
| `orchestrator/app.py` | FastAPI endpoints: /runs, /catalog, /events, /artifacts |
| `orchestrator/engine.py` | DAG engine chạy workflow tuần tự |
| `vision/navigator.py` | **Core loop**: chạy 1 test case end-to-end, quản lý 5 sub-agent |
| `vision/detect/__init__.py` | Backend ladder: rtdetr → heuristic → oracle (auto fallback) |
| `vision/detect/heuristic.py` | Classical CV detector (Canny + saturation + adaptive threshold) |
| `vision/detect/rtdetr.py` | RT-DETR inference (cần checkpoint `RTDETR_MODEL`) |
| `vision/detect/oracle.py` | Lấy element từ uiautomator (không phải vision, chỉ fallback/labeling) |
| `vision/ocr.py` | OCR ladder: PaddleOCR → Tesseract → oracle |
| `vision/planner.py` | Dual engine: LLM planner + deterministic rule engine (VN/EN) |
| `vision/executor.py` | PlanAction → lệnh tap/swipe/text qua DeviceClient |
| `vision/verifier.py` | 3 check: pixel diff, expected text (OCR), VHAL signal |
| `vision/healer.py` | Self-healing 4 tầng: T1 re-detect, T2 text-match, T3 VLM, T4 re-plan |
| `vision/reporter.py` | Sinh 4 output BTC: log, outcome, visual capture, report.html |
| `vision/device.py` | HTTP client nói chuyện với automation-server `/device/*` |
| `vision/llm.py` | LLM key pool: Anthropic + OpenAI, multimodal support |
| `vision/parser_nl.py` | Parse NL text / Excel → plan document JSON |
| `vision/som.py` | Vẽ Set-of-Marks (ID badges) lên screenshot |

### automation-server/

| File | Vai trò |
|:---|:---|
| `main.py` | FastAPI gateway: `/device/*` contract + `/catalog` + `/invoke` |
| `simulator.py` | SimAAOS: AAOS digital twin (demo không cần HW) |
| `adb_device.py` | Backend ADB: thiết bị thật qua `adb shell` |
| `gateway_device.py` | **MỚI**: Backend proxy HTTP đến ai-test-gateway trên CarSky |
| `preflight.py` | Kiểm tra chuỗi ADB trước demo |

### automation-server/ai-test-gateway/

| File | Vai trò |
|:---|:---|
| `main.py` | Server chạy trên CarSky: CAN reader + Zenoh publisher + ADB controller |
| `aivl.dbc` | CAN database definition (DBC format) |
| `blueprint_node.json` | CarSky Room Blueprint node config |
| `guide.md` | Hướng dẫn build Docker + deploy CarSky |
| `Dockerfile` | Container build (python:3.11-slim + adb) |
| `entrypoint.sh` | Container entrypoint |
| `a8-credential-login.json` | Credential CarSky |

### web/

| File | Vai trò |
|:---|:---|
| `src/` | Next.js app: workflow builder, chat SSE, report viewer |
| `.env` | DATABASE_URL (Neon Postgres) |

---

## 3. Cách Chạy

### Mode A: Local với Simulator (demo nhanh, không cần HW)

```powershell
# Terminal 1 — Device gateway (simulator)
cd automation-server
$env:DEVICE_BACKEND = "sim"
py -3.12 -m uvicorn main:app --port 8002

# Terminal 2 — AI orchestrator
cd ai-multi-agent
$env:PYTHONPATH = (Get-Location).Path
$env:CELERY_EAGER = "1"
py -3.12 -m uvicorn orchestrator.app:app --port 8001

# Terminal 3 — Web
cd web
npm run dev    # http://localhost:3000
```

### Mode B: Local với thiết bị Android thật (qua ADB)

```powershell
cd automation-server
$env:DEVICE_BACKEND = "adb"
# Kiểm tra device: py -3.12 preflight.py
py -3.12 -m uvicorn main:app --port 8002
# AI side không đổi gì
```

### Mode C: Qua CarSky Gateway (ai-test-gateway trên cloud)

```powershell
cd automation-server
$env:DEVICE_BACKEND = "gateway"
$env:GATEWAY_URL = "http://<carsky-gateway-url>:8080"
py -3.12 -m uvicorn main:app --port 8002
# AI side không đổi gì
```

### Env vars quan trọng

| Var | Thuộc | Giá trị |
|:---|:---|:---|
| `DEVICE_BACKEND` | automation-server | `sim` / `adb` / `gateway` |
| `ADB_SERIAL` | automation-server | Serial thiết bị (để trống = thiết bị duy nhất) |
| `GATEWAY_URL` | automation-server | URL ai-test-gateway (khi backend=gateway) |
| `AUTOMATION_SERVER_URL` | ai-multi-agent | `http://localhost:8002` (mặc định) |
| `AI_AGENT_KEYS` | ai-multi-agent | JSON key pool LLM (Anthropic/OpenAI) |
| `VISION_DETECTOR` | ai-multi-agent | `auto` / `rtdetr` / `heuristic` / `oracle` |
| `VISION_OCR` | ai-multi-agent | `auto` / `paddle` / `tesseract` / `oracle` |
| `RTDETR_MODEL` | ai-multi-agent | Path checkpoint RT-DETR (để trống = skip) |
| `DATABASE_URL` | web | Neon Postgres connection string |

---

## 4. Trạng Thái Hiện Tại

### ✅ Đã Hoàn Thành

| # | Hạng mục | Ghi chú |
|:---:|:---|:---|
| 1 | Core pipeline 5 sub-agent | navigator.py end-to-end, đã chạy trên Android thật |
| 2 | 3 backend detection | heuristic + oracle + rtdetr (code xong, cần checkpoint) |
| 3 | OCR ladder | PaddleOCR → Tesseract → oracle (code xong) |
| 4 | Planner dual engine | LLM + rule engine tiếng Việt/Anh, guardrails chống hallucinate |
| 5 | Self-healing 4 tầng | T1-T4 + chaos hook (đổi theme) |
| 6 | Verifier 3 lớp | pixel diff + OCR text + VHAL signal |
| 7 | Report generator | 4 output BTC: log JSON, outcome, screenshots, report.html |
| 8 | Automation server 3 backend | sim + adb + **gateway (MỚI)** |
| 9 | GatewayDevice client | Proxy HTTP đến ai-test-gateway, CAN read/write, screen record |
| 10 | AI-test-gateway server | CAN + Zenoh + ADB trên CarSky, Dockerfile + blueprint |
| 11 | Integration tests | 16 test GatewayDevice + route tests automation-server |
| 12 | Web dashboard | Next.js, SSE live, workflow builder |
| 13 | Tài liệu | Slide HTML, walkthrough, design docs, gateway guide |
| 14 | Demo video | Test suite V2 chạy thực tế |

### 🔄 Đang Dở / Chưa Merge

| # | Hạng mục | File liên quan |
|:---:|:---|:---|
| 1 | **6 file modified chưa commit** | Xem URGENT #1 bên dưới |
| 2 | **5 file untracked chưa add** | `AiVL/`, `a8-credential-login.json`, `aivl.dbc`, `entrypoint.sh`, `log-test.txt` |

---

## 5. 🔴 URGENT — Cần Fix Trước Khi Nộp BTC

### URGENT #1: Commit code chưa stage

```
Modified (chưa commit):
  automation-server/ai-test-gateway/Dockerfile
  automation-server/ai-test-gateway/blueprint_node.json
  automation-server/ai-test-gateway/main.py
  automation-server/ai-test-gateway/requirements.txt
  automation-server/gateway_device.py
  automation-server/tests/test_gateway_device.py

Untracked (chưa add):
  automation-server/AiVL/
  automation-server/ai-test-gateway/a8-credential-login.json   ⚠️ credential!
  automation-server/ai-test-gateway/aivl.dbc
  automation-server/ai-test-gateway/entrypoint.sh
  automation-server/log-test.txt
```

**Action**: `git add` + `git commit`. **⚠️ Cẩn thận**: `a8-credential-login.json` chứa credential — cân nhắc đưa vào `.gitignore` thay vì commit.

---

### URGENT #2: GatewayDevice.screenshot() trả về format khác

**Vấn đề**: `GatewayDevice.screenshot()` trả về `(bytes, width, height)` (tuple 3), trong khi AI side (`vision/device.py`) gọi HTTP `/device/screenshot` và parse JSON `{"image_b64": ...}`. Luồng qua HTTP hoạt động đúng vì `screenshot_b64()` encode lại thành dict, nhưng **screenshot raw từ AAOS VM trên CarSky có thể khác format/resolution** so với simulator.

**Rủi ro**: Detection threshold (heuristic.py chuẩn cho 1280px wide) có thể cần tune cho resolution khác.

**Action**: Test thử screenshot qua CarSky gateway, kiểm tra resolution. Nếu khác 1280, cần scale trong `heuristic.py` (đã có biến `scale = w_img / 1280`).

---

### URGENT #3: RT-DETR chưa có checkpoint

**Vấn đề**: `rtdetr.py` yêu cầu `RTDETR_MODEL` env trỏ tới checkpoint đã fine-tune. Chưa có → fall về `heuristic`. Heuristic hoạt động nhưng **không có class label semantic** (đoán type bằng geometry, không phải ML).

**Action nếu có thời gian**: Chạy auto-label trên CarSky → train RT-DETR trên Colab (~30 phút).
**Action nếu hết thời gian**: Chấp nhận heuristic, ghi rõ trong báo cáo.

---

### URGENT #4: GatewayDevice.set_theme() là stub — self-healing demo bị ảnh hưởng

**Vấn đề**: `gateway_device.py` dòng 344-350 — `set_theme()` trả `{"ok": false, "error": "not supported"}`. → Chaos hook (đổi theme giữa chừng) **không hoạt động** qua gateway.

**Impact**: Tiêu chí "adaptability" không demo được khi chạy trên CarSky.

**Action**: Thêm vào `ai-test-gateway/main.py`:
```python
@app.post("/api/android/theme")
async def android_theme(payload: ThemePayload):
    device = _require_adb()
    cmd = "cmd uimode night yes" if payload.theme == "night" else "cmd uimode night no"
    await asyncio.get_event_loop().run_in_executor(
        None, lambda: device.shell(cmd))
    return {"action": "theme", "theme": payload.theme, "status": "ok"}
```
Và cập nhật `GatewayDevice.set_theme()` gọi endpoint mới.

---

### URGENT #5: Đảm bảo OCR backend sẵn sàng

**Vấn đề**: Planner dựa vào text label từ OCR để chọn element. Nếu không cài PaddleOCR hoặc Tesseract → fall về oracle OCR (uiautomator text) → **không phải vision-based**.

**Action**:
```bash
pip install paddlepaddle paddleocr   # ~2GB, recommended
# HOẶC
pip install pytesseract  # nhẹ hơn, cần cài tesseract binary
```

---

### URGENT #6: Test end-to-end qua CarSky gateway

**Vấn đề**: Integration tests pass với mock server. **Chưa chạy pipeline AI đầy đủ** qua CarSky gateway thật.

**Rủi ro**: Screenshot format, latency, uiautomator dump có thể khác.

**Action**:
```powershell
cd automation-server
$env:DEVICE_BACKEND = "gateway"
$env:GATEWAY_URL = "http://<carsky-url>:8080"
py -3.12 -m uvicorn main:app --port 8002

# Test nhanh:
curl http://localhost:8002/device/state
curl http://localhost:8002/device/screenshot | python -c "import json,sys; print(len(json.load(sys.stdin)['image_b64']))"

# Chạy 1 test case AI:
# Mở web, workflow "Vision UI Navigation", gõ "Mở Settings"
```

---

### URGENT #7: Tạo báo cáo + video với dữ liệu AAOS thật

**Action**:
1. Chạy 3-5 test case qua CarSky (Settings, HVAC, Bluetooth)
2. Thu `report.html` với evidence screenshots
3. Quay video demo bằng `start_recording()` / `stop_recording()`
4. Đo completion rate, ghi vào slide/báo cáo

---

## 6. Thứ Tự Ưu Tiên

| Ưu tiên | Task | Thời gian |
|:---:|:---|:---:|
| **P0** | Commit code (#1) | 10 phút |
| **P0** | Cài OCR (#5) | 15 phút |
| **P0** | Test end-to-end qua CarSky (#6) | 1-2 giờ |
| **P1** | Chạy test case, thu report + video (#7) | 1-2 giờ |
| **P1** | Fix set_theme stub (#4) | 30 phút |
| **P2** | Train RT-DETR (#3) | 2-3 giờ |
| **P2** | Tune detection cho resolution AAOS (#2) | 30 phút |

---

## 7. API Contract Tham Chiếu Nhanh

### automation-server `/device/*` (AI side gọi)

| Method | Path | Body | Response |
|:---|:---|:---|:---|
| GET | `/device/state` | — | `{backend, width, height, theme}` |
| GET | `/device/screenshot` | — | `{image_b64, width, height, format, ts}` |
| POST | `/device/tap` | `{x, y}` | `{ok}` |
| POST | `/device/swipe` | `{x1, y1, x2, y2, duration_ms}` | `{ok}` |
| POST | `/device/text` | `{text}` | `{ok}` |
| GET | `/device/elements` | — | `{elements: [...]}` |
| GET | `/device/vhal/all` | — | `{ok, vhal: {key: val}}` |
| POST | `/device/vhal` | `{prop, value, area?}` | `{ok}` |
| POST | `/device/theme` | `{theme: "day"/"night"}` | `{ok}` |
| POST | `/device/reset` | — | `{ok}` |
| GET | `/device/events` | `?limit=50` | `{events: [...]}` |

### ai-test-gateway `/api/*` (chạy trên CarSky)

| Method | Path | Mô tả |
|:---|:---|:---|
| GET | `/api/android/screenshot` | Raw PNG binary |
| POST | `/api/android/tap` | `{x, y}` |
| POST | `/api/android/swipe` | `{x1, y1, x2, y2}` |
| POST | `/api/android/text` | `{text}` |
| POST | `/api/android/reset` | Wake + Home |
| GET | `/api/android/elements` | uiautomator dump → JSON |
| POST | `/api/android/record/start` | Bắt đầu quay |
| POST | `/api/android/record/stop` | Dừng + pull video |
| GET | `/api/android/record/download` | Tải video MP4 |
| GET | `/api/can/latest` | Toàn bộ CAN cache |
| GET | `/api/can/{msg}/{sig}` | 1 signal cụ thể |
| POST | `/api/gpio/speed` | `{value}` → Zenoh |
| POST | `/api/gpio/rpm` | `{value}` → Zenoh |
| POST | `/api/gpio/ac` | `{temp, ac_on}` → Zenoh |
| GET | `/health` | Status subsystems |

---

## 8. Tài Liệu Tham Khảo

| Tài liệu | Đường dẫn |
|:---|:---|
| Kiến trúc + tiêu chí BTC | `docs/vision-agent.md` |
| Slide thuyết trình | `docs/presentation/slides.html` (mở bằng browser) |
| Kịch bản demo + Q&A | `docs/vision-presentation.md` |
| Gateway build/deploy | `automation-server/ai-test-gateway/guide.md` |
| Device runbook | `docs/device-runbook.md` |
| Solution research | `solution.md` (root) |
| Walkthrough kỹ thuật | `walkthrough.md` (root) |
