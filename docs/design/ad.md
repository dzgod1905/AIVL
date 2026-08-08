# AD — Architecture Design: Vision-Based UI Navigation Agent

| | |
|---|---|
| Tài liệu | Architecture Design (AD) |
| Hệ thống | TEX — Vision-Based UI Navigation Agent (Challenge #7) |
| Người đọc | Thành viên đội, giám khảo kỹ thuật |
| Tài liệu con | [DD-01..DD-12](README.md) — thiết kế chi tiết từng chức năng |
| Tài liệu liên quan | [vision-agent.md](../vision-agent.md) (vận hành), [vision-handbook.md](../vision-handbook.md) (kiến thức nền), [vision-presentation.md](../vision-presentation.md) (kịch bản pitch) |

## 1. Bối cảnh và yêu cầu

### 1.1 Bài toán (theo đề BTC)

Xây dựng AI Agent: hiểu giao diện HMI từ ảnh chụp màn hình, tự điều hướng
AAOS/IVI, thực hiện Click/Swipe/Input, xác minh trạng thái bằng computer
vision, tự phục hồi (self-healing) khi giao diện thay đổi.

### 1.2 Output bắt buộc và tiêu chí chấm

| Output bắt buộc | Tiêu chí chấm |
|---|---|
| Step-by-Step Execution Log | 1. Element detection accuracy |
| Final Task Outcome (Success/Failed) | 2. Task completion rate |
| Visual State Capture (screenshot mỗi bước) | 3. Adaptability / self-healing |
| Comprehensive Summary Report (root cause + completion rate) | |

### 1.3 Yêu cầu phi chức năng (đội tự đặt)

- **Demo không được chết**: mọi phụ thuộc nặng (GPU model, OCR, LLM key,
  thiết bị thật) đều phải có fallback tự động.
- **Bằng chứng trên hết**: mọi quyết định/hành động/heal đều ghi lại được và
  trình chiếu được (evidence-first).
- **Trung thực quan sát được**: log phải luôn nói rõ perception đang chạy
  bằng vision thật hay fallback (không "giả vờ vision").
- **Một đường ranh tích hợp**: AI side và automation side (đội automation +
  VDP/CarSky) chỉ chạm nhau qua một REST contract.

## 2. Quyết định kiến trúc chính (ADR)

### ADR-1 — Detection-first + LLM reasoning, không pure-VLM, không hierarchy

- **Quyết định**: tách perception (detector chuyên biệt + OCR) khỏi reasoning
  (LLM/rules); LLM chỉ chọn phần tử theo số Set-of-Marks, không bao giờ sinh
  tọa độ. Không dùng UI hierarchy làm nguồn grounding chính.
- **Lý do**: VLM thuần grounding kém trên UI thật (GPT-4o 0.8%, Claude
  Computer Use 17.1% trên ScreenSpot-Pro; OmniParser+GPT-4o 39.6 chứng minh
  detect-trước thắng); hierarchy vỡ khi resource-id đổi (mất điểm
  adaptability) và vi phạm tinh thần "vision-based".
- **Hệ quả**: cần tự xây detector (DETR track) + cơ chế SoM + guardrails;
  đổi lại được cả 3 tiêu chí chấm.

### ADR-2 — RT-DETR làm detector chính, thang fallback 3 bậc

- **Quyết định**: `rtdetr` (fine-tune từ `PekingU/rtdetr_r50vd`) → `heuristic`
  (classical CV 3-cue) → `oracle` (accessibility tree, chỉ auto-label +
  fallback cuối). Chọn backend theo env/config, "auto" tự trượt xuống và ghi
  rõ backend đã chạy.
- **Lý do**: DETR gốc ~500 epochs không kịp 3 tuần; RT-DETR pretrained
  fine-tune ~20 epochs, giữ tinh thần DETR (set prediction, không NMS) và
  ngang/hơn YOLO (53.1 AP / 108 FPS COCO, CVPR 2024). Heuristic đảm bảo demo
  chạy mọi nơi; oracle đảm bảo pipeline sống trước khi model train xong.
- **Hệ quả**: mọi element mang `source`/`text_source`; giám khảo kiểm chứng
  được tính trung thực.

### ADR-3 — Ground truth tự động từ accessibility tree (auto-labeling)

- **Quyết định**: sinh dataset COCO bằng random-walk UI + oracle bbox/class
  (`uiautomator dump` trên máy thật, layout ground-truth trên simulator);
  augment theme/layout nằm ngay trong quá trình thu thập.
- **Lý do**: cùng cách OmniParser xây 67k ảnh từ DOM; cho hàng nghìn ảnh gán
  nhãn trong vài phút, 0 công gán tay — đòn bẩy lớn nhất của DETR track.

### ADR-4 — Verification "Data + Vision" 3 lớp

- **Quyết định**: sau mỗi action kiểm (1) pixel diff, (2) expected text trên
  màn hình mới, (3) tín hiệu xe VHAL qua gateway; check ngữ nghĩa quyết định
  khi có mặt, diff chỉ quyết khi không còn gì khác.
- **Lý do**: UI hiển thị đúng chưa chắc trạng thái xe đúng — đối chiếu tầng
  tín hiệu là vai trò test engineer thật và là cross-vertical bonus của đề.

### ADR-5 — Self-healing 4 tầng, rẻ trước đắt sau

- **Quyết định**: T1 re-detect (đổi backend + upscale) → T2 OCR text match →
  T3 VLM nhìn ảnh SoM → T4 re-plan LLM/rules; mọi heal ghi `heal_event`.
- **Lý do**: tiêu chí 3 cần chứng minh ĐANG thích ứng, không chỉ nói; log
  heal chính là bằng chứng chấm được. Demo chủ động bằng hook `chaos`
  (đổi theme/layout giữa run).

### ADR-6 — Device gateway contract là đường ranh tích hợp duy nhất

- **Quyết định**: AI side chỉ gọi REST `/device/*` (screenshot, tap, swipe,
  text, elements, vhal, theme/layout, reset). Simulator AAOS built-in là
  reference implementation; backend `adb` cho máy thật; đội automation/VDP
  implement cùng contract.
- **Lý do**: dev song song không chặn nhau; đổi môi trường = đổi 1 biến env;
  đúng triết lý TEX "AI suy luận, Automation thực thi".

### ADR-7 — Tích hợp như unit tự mô tả của nền tảng workflow

- **Quyết định**: 4 unit (`tc_parser`, `ui_detector`, `ui_navigator`,
  `report_generator`) khai `SPEC` (params + defaults), đăng ký 1 dòng trong
  registry; catalog/queue/validation/builder UI tự derive. Vòng lặp
  per-instruction nằm TRONG `ui_navigator` (cần phản hồi chặt millisecond),
  còn Parse → Navigate → Report là DAG workflow nhìn thấy được trên web.
- **Lý do**: tái dùng nguyên hạ tầng orchestrator/Celery/SSE/builder sẵn có;
  demo multi-agent rõ ràng với giám khảo.

## 3. Kiến trúc tổng thể

### 3.1 Sơ đồ container

```mermaid
flowchart LR
    subgraph WEB["web - Next.js :3000"]
        UI[Builder / Session chat<br/>SSE + vision result cards]
        API["API routes (proxy + token)"]
    end
    subgraph ORCH["ai-multi-agent :8001"]
        APP[Orchestrator FastAPI<br/>/runs /catalog /events /artifacts]
        ENG[Engine - per-run loop]
        subgraph UNITS["node units (Celery)"]
            TP[tc_parser]
            NAV[ui_navigator]
            RG[report_generator]
            DET[ui_detector]
        end
        VIS["vision/ core library<br/>detect - ocr - som - planner<br/>executor - verifier - healer - reporter"]
        ART[(artifacts/<br/>screenshots, logs, report.html)]
    end
    subgraph GW["automation-server :8002"]
        DC["/device/* contract"]
        SIM[SimAAOS simulator]
        ADB[AdbDevice - may that]
    end
    LLM[(LLM API pool<br/>optional)]
    UI --> API --> APP --> ENG --> UNITS
    NAV --> VIS
    TP --> VIS
    RG --> VIS
    DET --> VIS
    VIS -->|httpx| DC
    DC --> SIM
    DC --> ADB
    VIS -.-> LLM
    VIS --> ART
    API -->|/api/artifacts proxy| APP
```

### 3.2 Thành phần và trách nhiệm

| Thành phần | Trách nhiệm | DD |
|---|---|---|
| Device gateway (simulator + adb) | Mắt/tay vật lý: screenshot, tap/swipe/text, oracle, VHAL, hook chaos | DD-01 |
| Detection (rtdetr/heuristic/oracle) | Từ pixel ra danh sách element có bbox/type/confidence | DD-02 |
| OCR + Set-of-Marks | Gắn nhãn chữ + đánh số element cho LLM chọn | DD-03 |
| Test Case Parser | NL (Việt/Anh) → danh sách bước có cấu trúc | DD-04 |
| Planner | 1 bước → 1 PlanAction có guardrails | DD-05 |
| Executor | PlanAction → lệnh gateway, log lệnh adb tương đương | DD-06 |
| Verifier | diff + text + VHAL → verdict + evidence | DD-07 |
| Self-Healing | 4 tầng phục hồi + heal_event | DD-08 |
| Navigator | Vòng lặp per-step, chaos hook, metrics, artifacts | DD-09 |
| Reporter | 4 output BTC (report.html/md/json) | DD-10 |
| Web integration | Units/SPEC/registry/catalog, artifacts proxy, render kết quả | DD-11 |
| DETR track | autolabel → train → eval (mAP, click accuracy) | DD-12 |

### 3.3 Luồng chính: một test case end-to-end

```mermaid
sequenceDiagram
    autonumber
    participant U as User (web chat)
    participant O as Orchestrator
    participant P as tc_parser
    participant N as ui_navigator
    participant G as Device gateway
    participant R as report_generator
    U->>O: POST /runs {test case NL}
    O->>P: parse (LLM|rules)
    P-->>O: {goal, steps[]}
    O->>N: navigate ({{parse.output}})
    loop moi buoc instruction
        N->>G: GET /device/screenshot (BEFORE)
        N->>N: detect + OCR + SoM
        N->>N: plan (LLM|rules + guardrails)
        N->>G: POST /device/tap|swipe|text
        N->>G: GET /device/screenshot (AFTER)
        N->>N: verify (diff + text)
        N->>G: GET /device/vhal (signal check)
        alt verify fail / khong tim thay element
            N->>N: self-heal T1..T4 roi thu lai
        end
    end
    N-->>O: execution log + metrics + screenshots
    O->>R: report ({{navigate.output}})
    R-->>O: report.html/md + summary
    O-->>U: SSE step_status + vision result cards + link report
```

## 4. Mô hình dữ liệu

| Cấu trúc | Định nghĩa tại | Vai trò |
|---|---|---|
| `Element` | `vision/types.py::element()` | đơn vị grounding: element_id (SoM), type, text, bbox, center, confidence, state, source, text_source |
| `PlanAction` | `vision/types.py::PlanAction` (pydantic) | quyết định 1 bước: action ∈ {CLICK, INPUT, SWIPE, WAIT, VERIFY, DONE}, target_element_id, value, repeat (1..30), expected_state, planner |
| Step record | `vision/navigator.py::_run_step` | log 1 bước: perception meta, plan, executed(commands), verify(checks), heals[], screenshots, latency |
| Nav result | `vision/navigator.py::run_navigation` | goal, final_outcome, steps[], metrics, run_name, chaos_events, device |
| Artifacts layout | `artifacts/<run>/step_NN_{before,som,after}.png`, `execution_log.json`, `report.{html,md}` | Visual State Capture + report BTC |

Tất cả JSON-serializable (đi qua Celery/DB/SSE); ảnh full nằm trên đĩa, JSON
chỉ mang path + thumbnail JPEG nhỏ.

## 5. Triển khai và cấu hình

| Môi trường | Gateway backend | Ghi chú |
|---|---|---|
| Dev/demo laptop | `DEVICE_BACKEND=sim` | không cần hardware/GPU/key; eager mode không cần Redis |
| Thiết bị Android thật / emulator AAOS | `DEVICE_BACKEND=adb` | USB debugging; VHAL chỉ trên build AAOS (verifier tự bỏ qua nếu thiếu) |
| VDP/CarSky (chính thức) | automation team implement `/device/*` | AI side đổi `AUTOMATION_SERVER_URL` |

Cấu hình phân tầng: env (`VISION_DETECTOR`, `VISION_OCR`, `PLANNER_MODE`,
`RTDETR_MODEL`, `ARTIFACTS_DIR`...) làm mặc định; per-step config trong
builder đè lên theo từng workflow. Danh sách đầy đủ:
[vision-agent.md mục 6](../vision-agent.md).

## 6. Thuộc tính chất lượng

- **Độ tin cậy**: thang degrade tự động ở mọi tầng (detector, OCR, planner,
  LLM key pool, VHAL check); một run không bao giờ chết vì thiếu phụ thuộc
  tùy chọn — nó degrade và GHI LẠI đã degrade thế nào.
- **Bảo mật**: bearer token cho mọi route orchestrator/gateway (dev để trống
  = tắt); `/artifacts` là route có token + chống path traversal (containment
  check), web proxy chèn token server-side; token không bao giờ xuống browser.
- **Hiệu năng**: ~1.2–1.5 s/bước trên laptop CPU (đo E2E 26/07/2026), mục
  tiêu 0.6–0.8 s/frame với RT-DETR trên GPU (chuẩn OmniParser V2). Payload
  JSON mỗi run giữ nhỏ (thumbnail ≤ ~15 KB/bước).
- **Khả năng mở rộng**: thay detector = thêm 1 backend module; thay LLM = đổi
  key pool; thay thiết bị = đổi 1 env; thêm màn hình mới cho sim = thêm
  layout entries; onboard HMI khác = chạy lại autolabel + cập nhật synonyms.
- **Kiểm thử được**: 30 unit test pure-function cho lõi quyết định
  (`ai-multi-agent/tests/`), gồm regression test cho từng bug đã sửa qua
  review; smoke E2E + chaos chạy được bằng 2 lệnh REST.

## 7. Ánh xạ tiêu chí BTC → thành phần → bằng chứng

| Tiêu chí | Thành phần | Bằng chứng nộp được |
|---|---|---|
| Element detection accuracy | DD-02, DD-12 | mAP@0.5 + precision/recall/click accuracy từ `eval_detector.py`; ảnh SoM |
| Task completion rate | DD-04..DD-09 | `metrics.completion_rate` mỗi run; E2E đo 5/5 = 100% |
| Adaptability / self-healing | DD-08, DD-01 (chaos) | heal_events + chaos run đo 6/6 với 1 bước được T4 cứu |
| 4 output bắt buộc | DD-09, DD-10 | execution_log.json, final_outcome, screenshots, report.html |

## 8. Rủi ro kiến trúc còn lại

| Rủi ro | Giảm thiểu |
|---|---|
| Checkpoint RT-DETR chưa train trên dữ liệu VDP thật | hạ tầng train/eval sẵn; heuristic+oracle giữ demo sống; kế hoạch train tuần 2 |
| VHAL property id thực tế khác mapping | mapping best-effort có tài liệu; verifier bỏ qua check khi gateway không trả lời |
| UI thật phức tạp hơn simulator | late binding per-step + self-healing; autolabel chạy lại trên UI thật trong vài giờ |
| Latency LLM khi demo mạng yếu | planner rules deterministic là đường chạy không mạng |
