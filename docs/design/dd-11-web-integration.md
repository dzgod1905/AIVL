# DD-11 — Tích hợp nền tảng workflow và web UX (Detailed Design)

> Một phần của bộ tài liệu thiết kế Vision-Based UI Navigation Agent.
> Kiến trúc tổng thể: [ad.md](ad.md). Danh mục DD: [README.md](README.md).

## 1. Mục đích và phạm vi

Chức năng này nối lõi vision (DD-02..DD-10) vào nền tảng TEX sẵn có: 4 unit
vision tự khai báo SPEC và đăng ký 1 dòng vào registry, orchestrator derive
catalog/queue/validation, engine render biến `{{ref}}` giữa các step, web
hiển thị kết quả vision dưới dạng card có badge/thumbnail/link report và
stream tiến độ live qua SSE. Đây là hiện thực của ADR-7 trong AD.

Phục vụ tiêu chí BTC: gián tiếp cả 3 tiêu chí (đưa bằng chứng detection,
completion rate, self-healing lên màn hình demo), và trực tiếp 4 output bắt
buộc: execution log, final outcome, visual capture, summary report đều đến
tay giám khảo qua đường artifacts + session chat này.

KHÔNG làm: logic perception/planning/healing (DD-02..DD-09), nội dung report
(DD-10), contract thiết bị (DD-01). Cũng không đụng vào cơ chế re-ask /
paused_for_human sẵn có của engine, chỉ tái dùng.

## 2. Vị trí trong kiến trúc

Browser gọi Next.js API routes (proxy chèn bearer token server-side);
routes gọi orchestrator FastAPI; engine dispatch unit qua Celery; unit vision
ghi artifacts ra đĩa và emit tiến độ ngược lên EventBus của run.

```mermaid
flowchart LR
    B[Browser session chat] --> W[Next.js API routes]
    W -->|proxy chen token| O[Orchestrator FastAPI]
    O --> E[Engine per-run loop]
    E -->|send_task| U[Celery unit vision]
    U -->|emit step_progress| V[EventBus SSE]
    V --> W
    U --> A[ARTIFACTS_DIR]
    O -->|route GET artifacts| A
```

## 3. Thiết kế chi tiết

### 3.1 Cấu trúc code

| File | Hàm / lớp chính | Trách nhiệm |
|---|---|---|
| `ai-multi-agent/node/registry.py` | `_MODULES`, `UNITS`, `TASK_BY_AGENT`, `CATEGORIES`, `UNIT_IDS`, `QUEUES` | Điểm sửa duy nhất khi thêm tool: import module + append 1 dòng; mọi bảng còn lại derive từ SPEC, duplicate id raise `ValueError` |
| `ai-multi-agent/node/vision/ui_navigator.py` | `SPEC`, `run`, `_make_emit`, `_resolve_test_case` | SPEC tự mô tả (params + `defaults` timeoutSec 600 / maxAttempts 1); task đọc `runId`/`stepKey` từ payload để emit `step_progress` |
| `ai-multi-agent/orchestrator/app.py` | `_require_token`, `_catalog`, `artifact_file`, `create_run`, `run_events` | REST surface: catalog derive từ UNITS (kèm `defaults`), validate unitId, route `/artifacts` có token + containment check, SSE stream |
| `ai-multi-agent/orchestrator/engine.py` | `Engine._build_input`, `_resolve_ref`, `_render_prompt`, `_execute_step`, `_strip_b64` | Render `{{ref}}` thành JSON, gắn runId/stepKey vào payload Celery, strip `_b64` trước khi emit SSE |
| `web/src/app/api/artifacts/[...path]/route.ts` | `GET` | Proxy read-only: browser không giữ token, route chèn `orchHeaders()` server-side rồi stream body về |
| `web/src/app/session/[id]/page.tsx` | `startSSE`, `finalize`, `visionKind`, `NavigatorResult`, `ReportResult`, `DetectorResult`, `ParserResult` | Chat + DAG live; nhận `step_progress`; phân loại output theo shape và render vision card |
| `web/src/app/builder/page.tsx` | `stepLimits`, effect load workflow, `ParamEditor`, `variablesFor` | Seed step mới bằng `defaults` per-unit; migration `promptTemplate` -> `user_prompt` và cờ session legacy khi load |
| `web/src/db/seed.ts` | `seedWorkflow`, `main` | 3 workflow vision seed: Vision UI Navigation, Vision Self-Healing Demo, Vision Detector |

### 3.2 Luồng xử lý

```mermaid
sequenceDiagram
    participant B as Browser
    participant W as Web API route
    participant O as Orchestrator
    participant E as Engine
    participant N as ui_navigator task
    B->>W: POST api runs voi workflowId va input
    W->>O: POST runs kem bearer token
    O->>E: create_run sau khi validate unitId
    E->>E: render ref parse.output thanh JSON string
    E->>N: send_task payload input, config, runId, stepKey
    N-->>E: bus.emit step_progress theo tung sub-step
    E-->>B: SSE step_status voi output da qua strip b64
    B->>W: GET api runs id de finalize
    O-->>B: full output kem thumb_after_b64 tu SQLite
    B->>W: click link GET api artifacts run file
    W->>O: GET artifacts rel_path kem token server-side
    O-->>B: FileResponse sau containment check
```

Diễn giải: (1) session page POST `/api/runs`; orchestrator từ chối 400 nếu
`unitId` không nằm trong `UNIT_IDS`. (2) `_build_input` chỉ feed
`session_text`/`file` khi config có cờ `session` (hoặc
`take_input_from: "session"`); prompt template lấy từ `promptTemplate`
(legacy, thắng nếu có) hoặc `config.user_prompt`, rồi `_render_prompt` thay
`{{ref}}` bằng giá trị: dict/list serialize bằng `json.dumps(ensure_ascii=False)`.
(3) Payload Celery mang thêm `runId`/`stepKey`; `ui_navigator.run` dựng emitter
qua `orchestrator.events.bus` để bắn `step_progress` (chỉ hiệu lực eager mode).
(4) Khi step DONE, engine emit `step_status` với output đã qua `_strip_b64`
(bỏ đệ quy mọi key kết thúc `_b64`); browser hiển thị narration live, và khi
run kết thúc thì `finalize()` refetch `GET /runs/{id}` để lấy full output có
thumbnail. (5) `visionKind` phân loại output theo field đặc trưng
(`som_thumb_b64` -> detector, `report_html` -> report, `final_outcome` +
`steps` -> navigator, `steps` + `parser` -> parser) và render card tương ứng;
link evidence trỏ `/api/artifacts/<run>/<file>`, proxy web chèn token rồi
orchestrator kiểm tra containment trước khi trả `FileResponse`.

### 3.3 Quyết định thiết kế đáng chú ý

- **SPEC tự mô tả + registry 1 dòng**: thêm tool chỉ cần 1 module có `SPEC` +
  task `run` và 1 dòng append `_MODULES`; UNITS/TASK_BY_AGENT/CATEGORIES/
  UNIT_IDS/QUEUES đều derive, queue routing derive từ tên task trong
  `shared/celery_app.py`. Trade-off: SPEC là dict thường, không pydantic,
  nên lỗi khai báo chỉ lộ lúc import (duplicate id raise ngay).
- **`defaults` per-unit thay vì mở khóa timeout cho user**: builder cố định
  `STEP_TIMEOUT_SEC = 30` / `STEP_MAX_ATTEMPTS = 5` trong code, nhưng
  `stepLimits()` ưu tiên `catalog.defaults`; `ui_navigator` khai 600s /
  1 attempt vì một run navigation là nhiều vòng device round-trip và
  retry/healing đã nằm bên trong unit (docstring SPEC ghi rõ).
- **Render `{{ref}}` dict/list thành JSON, không Python repr**: comment trong
  `_render_prompt` nêu lý do: downstream (vision unit, LLM prompt) phải parse
  lại được; repr với single quote sẽ làm `json.loads` trong
  `_resolve_test_case` của ui_navigator thất bại. Kèm quy ước segment đầu
  `output` trong ref trỏ vào root của step_output (skip, không index vào).
- **runId/stepKey đi trong payload, không dùng helper chung**: docstring
  `ui_navigator.run` ghi rõ không dùng `run_step()` vì helper không truyền
  runId/stepKey; `_make_emit` chỉ hoạt động eager mode (chung process, chung
  EventBus), broker mode emit rơi vào bus không subscriber, là no-op chủ đích.
- **SSE strip `_b64`**: comment trong `_execute_step` nêu thumbnail base64 ở
  lại DB/output nhưng không được bloat stream; browser refetch full qua REST
  khi finalize. Trade-off: live view không có ảnh cho tới khi run kết thúc.
- **`/artifacts` là route thường, không `app.mount(StaticFiles)`**: comment
  trong app.py ghi mounted sub-app sẽ bypass dependency `_require_token`.
  Containment check dùng `os.path.commonpath`; comment ghi chú `ValueError`
  khi cross-drive trên Windows được coi là deny, chặn traversal `../` bất kể
  encoding.
- **Builder migration `promptTemplate` -> `user_prompt`**: comment trong
  effect load ghi bug thật: step cũ (và cả workflow vision seed) lưu wiring
  `{{parse.output}}` trong `promptTemplate`; builder chỉ edit qua param
  `user_prompt`, nên nếu không migrate cho MỌI unit có khai `user_prompt`
  (không chỉ category ai_agent) thì một lần mở-rồi-lưu sẽ lặng lẽ mất wiring.
  Cùng chỗ đó migrate cờ legacy `session_text`/`session_file` về `session`
  và seed các required param còn thiếu bằng default.

## 4. Interface

### 4.1 Input / Output

Payload engine gửi cho mọi unit qua Celery (`_execute_step`):

```json
{"input": {"session_text": "...", "prompt": "<rendered>", "file_b64": "..."},
 "attempt": 1, "config": {"user_prompt": "{{parse.output}}", "session": true},
 "runId": "<hex>", "stepKey": "navigate"}
```

Chữ ký thật phía unit: `def run(payload: dict[str, Any]) -> dict[str, Any]`
trả `{"input", "agent", "done", "attempt", "output"}`.

Catalog item (`_catalog()` trong app.py): `{id, name, type: "ai_agent",
category, description, inputSchema, outputSchema, params, defaults,
configurable}`.

Sự kiện SSE trên `GET /runs/{id}/events`: `snapshot` (status + step map lúc
subscribe), `step_status` (kèm `output` đã strip `_b64` khi done),
`step_progress` (`{stepKey, detail}` từ unit), `step_reask`, `run_status`.

Artifacts: orchestrator `GET /artifacts/{rel_path:path}` -> `FileResponse`;
web `GET /api/artifacts/[...path]` re-encode từng segment, forward
`content-type`, ép `cache-control: no-store`.

### 4.2 Cấu hình

| Cấu hình | Nơi đọc | Ý nghĩa |
|---|---|---|
| `ORCH_API_TOKEN` (`config.API_TOKEN`) | `_require_token` | Rỗng = tắt auth (dev, có log warning); có giá trị = bearer bắt buộc, so sánh constant-time |
| `ARTIFACTS_DIR` | `artifact_file` | Gốc chứa evidence; mọi path phải contained trong đây |
| `AI_MULTI_AGENT_URL` + `orchHeaders()` | web route artifacts | URL orchestrator + token chèn server-side |
| `WORKFLOW_CONCURRENCY` / `SESSION_CONCURRENCY` | `_acquire_slot` | Gate 2 tầng: số workflow distinct / số session song song mỗi workflow |
| `REASK_DELAY_SEC` | `_execute_step` | Nghỉ giữa các lần re-ask |
| Per-step `timeoutSec`, `maxAttempts` | seed/builder -> engine | Vision seed đặt chủ đích: parse 90s, navigate 600s, report 120s, đều maxAttempts 1 |
| Per-step `config.session` | `_build_input` | Cờ opt-in feed session text + file; ui_navigator khai `required: true` để builder luôn materialize key này |

## 5. Xử lý lỗi và fallback

| Tình huống | Hành vi (theo code) |
|---|---|
| `unitId` lạ trong POST /runs | 400 `unknown ai_agent unitId` trước khi tạo run (chặn task name do attacker kiểm soát) |
| Path ngoài `ARTIFACTS_DIR` hoặc cross-drive (`commonpath` raise `ValueError`) | 403 `path outside artifacts dir` |
| Artifact không tồn tại | 404 `no such artifact`; web proxy forward nguyên status kèm text `artifact not available` |
| Orchestrator unreachable từ web proxy | 502 `orchestrator unreachable` |
| Task Celery raise exception | Engine bắt, `done=false`, `output={"error": ...}`, re-ask theo `maxAttempts`/`timeoutSec`; breach -> step failed với `max_attempts_exceeded` hoặc `timeout`, run failed |
| Emit `step_progress` ở broker mode | Bus của worker không có subscriber, event rơi lặng lẽ (no-op chủ đích, docstring `_make_emit`) |
| Queue SSE timeout 1s | Gửi `: keepalive`, re-check trạng thái terminal rồi đóng nếu run đã xong |
| Reattach SSE sau khi run kết thúc | `snapshot` mang status terminal, page đóng EventSource và `finalize()` (comment: sự kiện run_status terminal đã bắn trước khi subscribe) |
| Web DB `workflow_runs.status` không bao giờ cập nhật | `reconstruct()` đọc status thật từ `GET /runs/{id}` của orchestrator, không tin run.status ở web DB (comment trong page.tsx) |
| Output shape không nhận diện được | `visionKind` trả `generic`, rơi về rendering text/rows cũ, không vỡ card |
| Catalog load fail ở builder | Message `Failed to load catalog - is the orchestrator running?` |
| `ORCH_API_TOKEN` rỗng | Auth tắt + warning log yêu cầu set trước deploy multi-machine |

## 6. Kiểm thử và bằng chứng

- `tests/test_vision_core.py` (30 test, pass 26/07/2026) cover lõi vision,
  KHÔNG có test riêng cho lớp tích hợp này; đây là khoảng trống có chủ đích
  (ưu tiên hackathon), bù bằng E2E qua chính đường ống này.
- Bằng chứng E2E 26/07/2026 (simulator, laptop CPU): run 5 bước tiếng Việt
  5/5 = 100% completion, ~1.3-1.5s/bước, verify chéo VHAL khớp; chaos run
  đổi theme 6/6 với 1 bước được T4 cứu. Cả hai run đều đi trọn pipeline
  DD-11: seed workflow -> POST /runs -> render `{{parse.output}}` ->
  step_progress SSE -> vision cards -> mở report.html qua artifacts proxy.
- 3 workflow seed (E/F/G trong seed.ts) là fixture demo lặp lại được: Vision
  UI Navigation (parse -> navigate -> report), Vision Self-Healing Demo
  (chaos theme), Vision Detector (perception 1 step).

## 7. Giới hạn và hướng mở rộng

- Run state sống trong memory (`Engine.runs`): restart orchestrator làm
  `get_run` trả None cho run cũ dù steps còn trong SQLite; SSE/resume mất.
  Hướng mở: rehydrate run từ DB khi khởi động.
- `step_progress` chỉ có ở eager mode; broker mode cần EventBus cross-process
  (Redis pub/sub) mới có narration live.
- Mỗi run chiếm 1 thread + `ar.get()` blocking; đủ cho demo, không phải
  thiết kế cho hàng trăm run song song.
- Live view không có thumbnail cho tới finalize (hệ quả strip `_b64`);
  có thể bổ sung URL thumbnail thay vì inline base64.
- Artifact link phụ thuộc `run_name` trong output; đổi tên thư mục run sẽ
  gãy link cũ. Hướng mở: id artifact ổn định + signed URL nếu cần chia sẻ
  ngoài phiên.
- Migration `promptTemplate` -> `user_prompt` chỉ chạy lúc load trong
  builder, chưa có script migrate DB một lần; row legacy vẫn tồn tại và
  `promptTemplate` vẫn thắng ở engine (giữ tương thích, nhưng là 2 nguồn
  chân lý cần dọn sau hackathon).
