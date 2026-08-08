# Vision-Based UI Navigation Agent (Challenge #7)

Tài liệu kiến trúc + vận hành của hệ Vision Agent tích hợp trong bộ khung
TEX (web + ai-multi-agent + automation-server). Đọc kèm:
[vision-handbook.md](vision-handbook.md) (kiến thức nền → chuyên sâu, map vào
code) và [vision-presentation.md](vision-presentation.md) (kịch bản thuyết
trình + Q&A).

## 1. Bài toán và cách bám tiêu chí chấm

Đề bài (slide BTC): AI Agent hiểu HMI từ screenshot, tự điều hướng AAOS/IVI,
thực hiện Click/Swipe/Input, xác minh trạng thái bằng computer vision, tự phục
hồi khi giao diện thay đổi. Bốn output bắt buộc và nơi chúng được sinh ra:

| Output BTC | Nơi sinh ra |
|---|---|
| Step-by-Step Execution Log | `ui_navigator` -> `execution_log.json` + step records |
| Final Task Outcome (Success/Failed) | `ui_navigator` -> `final_outcome` |
| Visual State Capture | screenshot before/SoM/after mỗi bước trong `artifacts/` |
| Comprehensive Summary Report | `report_generator` -> `report.html` + `report.md` |

Ba tiêu chí chấm và thành phần "ăn điểm":

| Tiêu chí | Thành phần | Bằng chứng định lượng |
|---|---|---|
| Element detection accuracy | RT-DETR (+ heuristic CV backup) | mAP@0.5, precision/recall, click accuracy (`vision/tools/eval_detector.py`) |
| Task completion rate | Planner + Executor + Verifier | `metrics.completion_rate` trong mọi run |
| Adaptability / self-healing | Healer 4 tầng + chaos demo | heal events trong report, run `chaos=theme` |

## 2. Kiến trúc

Nguyên tắc xương sống: **detection-first + LLM reasoning** (kiểu OmniParser),
KHÔNG pure-VLM đọc thẳng tọa độ (GPT-4o chỉ đạt 0.8% grounding trên
ScreenSpot-Pro), KHÔNG lệ thuộc UI hierarchy (vỡ khi resource-id đổi — mất
điểm adaptability). LLM chỉ được **chọn số ID** trên danh sách element đã
detect (Set-of-Marks) — không bao giờ sinh tọa độ.

```mermaid
flowchart LR
    subgraph web["web (Next.js)"]
        B[Builder / Session chat]
    end
    subgraph orch["ai-multi-agent (orchestrator + workers)"]
        P[tc_parser<br/>Parser agent]
        N[ui_navigator<br/>vòng lặp agent]
        R[report_generator<br/>Report agent]
        subgraph vis["vision/ (thư viện lõi)"]
            D[detect: rtdetr / heuristic / oracle]
            O[ocr + Set-of-Marks]
            PL[planner LLM+rules]
            EX[executor]
            V[verifier: diff + text + VHAL]
            H[healer 4 tầng]
        end
    end
    subgraph gw["automation-server (device gateway)"]
        SIM[SimAAOS simulator]
        ADB[AdbDevice - máy thật]
    end
    B --> P --> N --> R
    N --> D --> O --> PL --> EX --> V
    V -->|fail| H --> PL
    EX -->|"/device/tap,swipe,text"| gw
    D -->|"/device/screenshot"| gw
    V -->|"/device/vhal"| gw
```

Vòng lặp mỗi bước (trong `vision/navigator.py`):

```
capture BEFORE -> detect + OCR + SoM -> plan -> execute -> settle
               -> capture AFTER -> re-detect -> verify
               -> (fail) self-heal T1..T4 -> retry -> record evidence
```

### 6 agent TEX map vào code

| Agent (slide TEX) | Module | Unit chạy được |
|---|---|---|
| Parser | `vision/parser_nl.py` | `tc_parser` |
| Planner | `vision/planner.py` | (bên trong `ui_navigator`) |
| Execution | `vision/executor.py` | (bên trong `ui_navigator`) |
| Verification | `vision/verifier.py` | (bên trong `ui_navigator`) |
| Self-Healing | `vision/healer.py` | (bên trong `ui_navigator`) |
| Report | `vision/reporter.py` | `report_generator` |

`ui_navigator` là "agent của các agent": vì mỗi bước điều hướng cần vòng phản
hồi chặt (detect→plan→execute→verify→heal trong mili-giây tới giây), 4 agent
giữa nằm chung một Celery task; Parser và Report tách riêng để workflow DAG
trên web thể hiện đúng pipeline `Parse -> Navigate -> Report`.

### Ba tầng perception (và tính trung thực)

| Backend | Là gì | Khi nào |
|---|---|---|
| `rtdetr` | RT-DETR fine-tune trên dataset AAOS tự gán nhãn — model CỦA ĐỘI | chính thức, khi có checkpoint (`RTDETR_MODEL`) |
| `heuristic` | classical CV: Canny + saturation + adaptive threshold (3 cue hợp nhất) | dev/demo không cần GPU; backup tầng heal |
| `oracle` | accessibility tree của device (sim ground-truth / uiautomator) | CHỈ auto-label + fallback cuối; **không phải vision** |

Mọi element đều gắn `source` và `text_source`, mọi run đều ghi backend nào đã
chạy — giám khảo luôn thấy được lúc nào là vision thật, lúc nào là fallback.

## 3. Chạy hệ thống

### 3.1 Demo nhanh nhất (simulator, không cần GPU/API key/thiết bị)

```powershell
# Terminal 1 - device gateway (simulator AAOS)
cd automation-server
py -3.12 -m pip install fastapi "uvicorn[standard]" pillow
py -3.12 -m uvicorn main:app --port 8002

# Terminal 2 - orchestrator (eager mode, không cần Redis)
cd ai-multi-agent
py -3.12 -m pip install fastapi "uvicorn[standard]" celery redis httpx pydantic openpyxl pillow numpy opencv-python-headless
$env:PYTHONPATH = (Get-Location).Path
$env:CELERY_EAGER = "1"
py -3.12 -m uvicorn orchestrator.app:app --port 8001

# Terminal 3 - web
cd web
npm install ; npm run db:push ; npm run db:seed   # seed có sẵn 3 workflow Vision
npm run dev    # http://localhost:3000
```

Mở workflow **"Vision UI Navigation (AAOS)"** → New session → gõ:

> Mo Climate, bat AC, dat nhiet do ghe lai 20 do, sau do mo Settings, bat Bluetooth

Kết quả: DAG sáng dần `parse -> navigate -> report`; khung chat render kết
quả có cấu trúc (badge Success/Failed, completion rate, heal events, thumbnail
từng bước) và nút **Open full report** mở thẳng `report.html` — ảnh/report
được web proxy từ orchestrator qua `/api/artifacts/...` (kèm token, chống
path traversal). Unit dài hơi như `ui_navigator` tự khai `defaults`
(timeout 600s) nên workflow dựng tay trong builder cũng nhận đúng timeout.

Không cần web vẫn demo được bằng REST (xem `curl` mẫu trong
[vision-presentation.md](vision-presentation.md)).

### 3.2 Chạy trên thiết bị Android thật / emulator AAOS

```powershell
adb devices                      # thiết bị phải hiện ở đây (USB debugging ON)
cd automation-server
$env:DEVICE_BACKEND = "adb"      # + ADB_SERIAL nếu nhiều máy
py -3.12 -m uvicorn main:app --port 8002
```

Chỉ vậy — toàn bộ AI side không đổi (contract `/device/*` là đường ranh).
Trên điện thoại thường: screenshot/tap/swipe/text/uiautomator chạy đầy đủ;
VHAL (`cmd car_service`) chỉ có trên build AAOS, ở máy thường verifier tự bỏ
qua check signal (đã xử lý). Trên VDP/CarSky: đội automation chỉ cần expose
đúng các route `/device/*` (danh sách trong docstring `automation-server/main.py`).

### 3.3 Bật LLM planner (khuyến nghị khi demo chính thức)

Đặt `AI_AGENT_KEYS` (JSON array — xem `.env.example`). Có key: Parser + Planner
+ Heal T3/T4 + executive summary dùng LLM (kèm ảnh SoM nếu model hỗ trợ
vision). Không có key: toàn bộ chạy rule-based — demo không bao giờ chết vì
thiếu key.

### 3.4 DETR track (dataset -> train -> eval)

```bash
cd ai-multi-agent
# 1. tự gán nhãn qua gateway (sim đang chạy): ~1000 ảnh trong vài phút
python -m vision.tools.autolabel --out datasets/aaos --shots 1000
# 2. fine-tune trên Colab T4 (~30 phút / 20 epochs)
pip install -e ".[detr]"
python -m vision.tools.train_rtdetr --dataset datasets/aaos --out checkpoints/rtdetr-aaos
# 3. eval: mAP@0.5 + precision/recall + click accuracy
python -m vision.tools.eval_detector --dataset datasets/aaos --backend rtdetr
# 4. bật trong runtime
RTDETR_MODEL=checkpoints/rtdetr-aaos
```

## 4. Self-healing 4 tầng (tiêu chí adaptability)

| Tầng | Chiến lược | Code |
|---|---|---|
| T1 | Re-detect: đổi backend + upscale 1.5x (cứu icon nhỏ) | `healer.tier1_redetect` |
| T2 | OCR text match: định vị theo nhãn, bỏ qua type/threshold | `healer.tier2_text_match` |
| T3 | VLM fallback: gửi ảnh SoM hỏi model đa phương thức chọn ID | `healer.tier3_vlm` |
| T4 | Re-plan: LLM lập lại kế hoạch với ngữ cảnh lỗi / rules nới lỏng | `healer.tier4_replan` |

Demo trực tiếp: workflow **"Vision Self-Healing Demo (theme flip)"** — config
`chaos=theme` tự đổi giao diện ngày→đêm giữa run; agent re-detect bằng vision
và chạy tiếp. Mọi heal event đều vào report (giám khảo thấy được số bước "được
cứu").

## 5. Verification 3 lớp (Data + Vision)

1. **Vision diff** — before/after phải khác nhau với action mutating (bắt "tap
   không ăn").
2. **Expected text** — `expected_state` của planner phải đọc được trên màn
   hình mới (re-detect + OCR).
3. **Vehicle signal (VHAL)** — điểm khác biệt automotive: "bat AC" phải làm
   `HVAC_AC_ON=true` ở tầng dữ liệu xe, "dat nhiet do 20" phải khớp
   `HVAC_TEMPERATURE_SET:left=20.0`. UI nói gì, CAN/VHAL xác nhận nấy.

Luật quyết định: check ngữ nghĩa (text/signal) quyết định khi có mặt; pixel
diff chỉ quyết định khi không có gì ngữ nghĩa để kiểm.

## 6. Cấu hình

| Env | Mặc định | Ý nghĩa |
|---|---|---|
| `VISION_DETECTOR` | `auto` | `auto` = rtdetr -> heuristic -> oracle |
| `RTDETR_MODEL` | (rỗng = tắt) | checkpoint fine-tuned |
| `RTDETR_THRESHOLD` | `0.35` | ngưỡng confidence |
| `VISION_OCR` | `auto` | paddle -> tesseract -> oracle |
| `PLANNER_MODE` | `auto` | LLM (nếu có key) với guardrails, else rules |
| `ARTIFACTS_DIR` | `artifacts` | nơi lưu evidence |
| `VISION_SETTLE_MS` | `300` | chu kỳ poll chờ UI ổn định |
| (gateway) `DEVICE_BACKEND` | `sim` | `sim` \| `adb` |

Per-step config (đặt trong builder, đè lên env): `detector`, `ocr`, `planner`,
`verify` (full/vision/off), `self_healing`, `chaos` (off/theme/layout),
`stop_on_failure`, `reset_device`, `max_steps`.

## 7. Giới hạn hiện tại (nói thật với giám khảo)

- RT-DETR backend đã có đủ hạ tầng (train/eval/inference) nhưng **cần chạy
  train thật** để có checkpoint + con số mAP của đội; khi chưa có, hệ chạy
  heuristic CV (vision thật, không semantics) + oracle text fallback.
- OCR mặc định fallback oracle khi chưa cài PaddleOCR — cài `.[paddle]` để có
  đường OCR thuần vision.
- VHAL mapping trên thiết bị thật mới phủ 4 property HVAC chuẩn AAOS; cần
  đối chiếu tài liệu VDP khi tích hợp.
- Simulator là twin thu nhỏ của AAOS (5 màn hình chính) — đủ cho demo và
  train thử, không thay thế được đo đạc trên VDP.
