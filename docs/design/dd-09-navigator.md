# DD-09 — Navigator (Detailed Design)

> Một phần của bộ tài liệu thiết kế Vision-Based UI Navigation Agent.
> Kiến trúc tổng thể: [ad.md](ad.md). Danh mục DD: [README.md](README.md).

## 1. Mục đích và phạm vi

Navigator là vòng lặp agent chạy MỘT test case end-to-end trên thiết bị: với
mỗi bước instruction đã parse, nó thực hiện perceive -> plan -> execute ->
verify, và khi thất bại thì gọi self-healing 4 tầng rồi thử lại. Nó là nơi
"lắp ráp" toàn bộ các thành phần DD-01..DD-08 thành một run có bằng chứng.

Phục vụ tiêu chí BTC:

- **Task completion rate (tiêu chí 2)**: metrics `completion_rate` tính trung
  thực trên mọi bước, kể cả bước bị truncate.
- **Adaptability (tiêu chí 3)**: chaos hook đổi theme/layout giữa run để
  self-healing được kích hoạt và ghi lại ngay trong demo.
- **4 output bắt buộc**: Navigator tự sinh execution_log.json, final_outcome,
  và toàn bộ Visual State Capture (screenshot before/SoM/after mỗi bước);
  Reporter (DD-10) chỉ render lại cấu trúc này.

KHÔNG làm: không parse NL (DD-04, chỉ gọi lại `normalize_plan` khi nhận dict
upstream), không tự detect/plan/verify/heal (delegate cho DD-02..DD-08),
không render report (DD-10), không nói chuyện trực tiếp với thiết bị ngoài
`DeviceClient` (DD-01).

## 2. Vị trí trong kiến trúc

Unit Celery `ui_navigator` (node/vision/ui_navigator.py) là adapter mỏng của
nền tảng workflow; lõi vòng lặp nằm ở `vision/navigator.py::run_navigation`.

```mermaid
flowchart LR
    ENG[Engine per-run loop] --> UNIT[ui_navigator unit]
    UNIT --> NAV[run_navigation]
    UNIT -.->|emit step_progress| BUS[EventBus SSE]
    NAV --> PER[perceive DD-02 DD-03]
    NAV --> PLN[planner DD-05]
    NAV --> EXE[executor DD-06]
    NAV --> VER[verifier DD-07]
    NAV --> HEA[healer DD-08]
    NAV --> DEV[DeviceClient DD-01]
    NAV --> ART[artifacts dir]
```

## 3. Thiết kế chi tiết

### 3.1 Cấu trúc code

| File | Hàm / lớp chính | Trách nhiệm |
|---|---|---|
| `vision/navigator.py` | `run_navigation(test_case, conf, emit)` | Vòng lặp cả run: parse/normalize plan, reset device, chaos, gọi `_run_step` từng bước, đánh dấu skipped, tính metrics, try/finally lưu log + đóng client |
| `vision/navigator.py` | `_run_step(...)` | Một bước: capture BEFORE, perceive, plan (bọc TargetNotFound), execute, settle, capture AFTER, verify, tier-4 retry; mọi except đều trả record failed thay vì ném lên |
| `vision/navigator.py` | `_heal_grounding(...)` | Chạy tuần tự T1 re-detect, T2 text match, T3 VLM khi planner không tìm thấy element; ghi heal_event từng tầng |
| `vision/navigator.py` | `_trigger_chaos(device, chaos)` | Đổi theme night hoặc layout shifted giữa run; DeviceError chỉ thành event `ok: false` |
| `vision/navigator.py` | `_metrics(steps, started)` | total/succeeded/failed/skipped, completion_rate, heal_attempts, steps_saved_by_healing, avg_step_latency_ms, wall_time_s |
| `vision/navigator.py` | `_root_cause_from_verify`, `_finish` | Suy root cause từ check verify thất bại; đóng dấu latency_ms cho record |
| `node/vision/ui_navigator.py` | `SPEC`, `run(payload)` | Unit tự mô tả (params, timeout 600s, maxAttempts 1); task Celery `node.ui_navigator` lấy runId/stepKey để tạo emitter |
| `node/vision/ui_navigator.py` | `_resolve_test_case`, `_make_emit`, `_build_output` | Ưu tiên input prompt > session_text > config; tạo callback emit `step_progress` lên EventBus |
| `vision/artifacts.py` | `new_run_dir`, `save_png`, `save_json`, `thumb_b64`, `png_b64` | Kho bằng chứng: mỗi run một thư mục `nav_<timestamp>_<uuid4>`; PNG full trên đĩa, JSON chỉ mang path + thumbnail JPEG |

### 3.2 Luồng xử lý

```mermaid
sequenceDiagram
    autonumber
    participant U as ui_navigator unit
    participant N as run_navigation
    participant D as DeviceClient
    participant A as artifacts
    U->>N: test_case + conf + emit
    N->>N: parse hoac normalize plan, cat max_steps
    N->>D: state va reset
    loop moi buoc trong steps
        N->>N: chaos neu idx bang chaos_at
        N->>D: screenshot BEFORE
        N->>N: perceive roi draw SoM
        N->>A: save before va som PNG
        N->>N: plan_next, TargetNotFound thi heal T1..T3
        N->>D: tap swipe text roi wait_settled
        N->>D: screenshot AFTER
        N->>N: verify, fail thi tier4 replan mot lan
        N->>N: append step record va history
    end
    N->>N: danh dau skipped cho buoc bi cat
    N->>N: metrics va final_outcome
    N->>A: finally save execution_log json
    N->>D: finally close
    N-->>U: result dict
```

Giải thích ngắn:

1. **Resolve input**: unit ưu tiên prompt đã render (thường là
   `{{parse.output}}` dạng JSON của tc_parser), rồi session text, rồi config.
   JSON parse được thành dict thì truyền nguyên dict; navigator sẽ
   `normalize_plan` lại vì steps từ nơi khác có thể là string hoặc malformed.
2. **Truncate sớm**: `steps = all_steps[:max_steps]`, phần `dropped` giữ lại
   để cuối run ghi thành bước `skipped` với root_cause nêu rõ max_steps.
3. **Chaos**: `chaos_at = len(steps) // 2 + 1` khi chaos khác off và run có
   hơn 1 bước; sự kiện ghi vào `chaos_events` và phát qua emit.
4. **Per-step**: `_run_step` trả về record tự chứa (status mặc định failed,
   chỉ thành success khi verify pass hoặc verify_mode off); history dạng
   `[step i] instruction -> status (action)` được đưa lại cho planner.
5. **Tier-4 retry**: chỉ một lần, verify lại giữa AFTER và AFTER_RETRY, và
   loại trừ chính element đã click hụt (`exclude_element_id`).
6. **Kết thúc**: `final_outcome = Success` chỉ khi completion_rate đúng bằng
   100.0; `device_events` lấy best-effort. Khối finally luôn chạy: bổ sung
   metrics nếu nhánh crash chưa kịp tính, lưu execution_log.json, đóng client.

### 3.3 Quyết định thiết kế đáng chú ý

- **Truncation phải trung thực**: bước vượt max_steps không được lặng lẽ biến
  mất, vì completion_rate tính trên số bước thực thi sẽ báo 100% giả. Code ghi
  chúng thành `skipped` với root_cause `not executed: max_steps=N exceeded`,
  và mẫu số metrics gồm cả skipped, nên run bị cắt luôn ra Failed.
- **Bug thật đã sửa ở tier-4 retry** (comment trong code): action re-plan
  không có `expected_state` thì kế thừa từ action gốc, vì "the retry must
  satisfy the ORIGINAL goal: without this a last-resort click that merely
  changes pixels would pass". Không có dòng này, một click vu vơ làm đổi
  pixel đủ để diff check pass và bước fail được tính thành success.
- **try/finally bao trọn run**: dù bất kỳ nhánh nào return sớm (gateway chết,
  parser 0 bước) hay exception, execution_log.json vẫn được ghi và
  DeviceClient vẫn được close. Disk full khi ghi log chỉ warning + gắn
  `artifact_write_error`, kết quả in-memory vẫn trả về nguyên vẹn.
- **Emit là callback, không phải import cứng**: `_make_emit` chỉ hoạt động ở
  EAGER mode khi task chạy chung process với orchestrator và dùng chung
  EventBus in-memory; ở broker mode import vẫn thành công nhưng bus của
  worker không có subscriber nên event bị drop lặng lẽ, là no-op fallback có
  chủ đích (comment trong code). SSE nhờ đó hiện capture/plan/heal/verify
  sống, run nhiều phút không bao giờ trông như treo.
- **`run()` thay vì helper `run_step()` chung**: navigator cần runId/stepKey
  trong payload để tạo emitter, thứ helper chung không truyền qua; shape trả
  về giữ y hệt. Tương tự, param `session` khai `required: true` để builder
  luôn materialize key này, vì engine chỉ feed session_text khi key TỒN TẠI
  trong step config (workflow một bước phụ thuộc điều đó).
- **Mọi exception trong bước bị nuốt thành record failed**: DeviceError và
  Exception bất kỳ chỉ set root_cause rồi `_finish`; run tiếp tục các bước
  sau (trừ khi stop_on_failure) để report luôn có root cause đầy đủ thay vì
  một stack trace giữa chừng.

## 4. Interface

### 4.1 Input / Output

Chữ ký thật:

```python
def run_navigation(test_case: Any, conf: dict[str, Any],
                   emit: Emit | None = None) -> dict[str, Any]
# Emit = Callable[[str], None]

@celery_app.task(name="node.ui_navigator")
def run(payload: dict[str, Any]) -> dict[str, Any]
# payload: {input: {prompt, session_text}, config, runId, stepKey, attempt}
```

Output (Nav result, rút gọn theo code):

```json
{
  "goal": "...", "expected_outcome": "...", "parser": "llm|rules|upstream",
  "artifacts_dir": "artifacts/nav_20260726_153000_ab12",
  "run_name": "nav_20260726_153000_ab12",
  "config_used": {"detector": "...", "ocr": "...", "planner": "...",
                   "verify": "...", "self_healing": true, "chaos": "off"},
  "device": {}, "chaos_events": [{"type": "theme", "detail": "...", "ok": true}],
  "steps": [{
    "index": 1, "instruction": "...", "status": "success|failed|skipped",
    "perception": {"detector": {}, "ocr": {}, "element_count": 12},
    "plan": {}, "executed": {}, "verify": {"passed": true, "checks": []},
    "heals": [], "plan_retry": {}, "verify_retry": {},
    "screenshots": {"before": "...", "som": "...", "after": "..."},
    "thumb_after_b64": "...", "root_cause": "...", "latency_ms": 1350.0
  }],
  "metrics": {"total_steps": 5, "succeeded": 5, "failed": 0, "skipped": 0,
               "completion_rate": 100.0, "heal_attempts": 0,
               "steps_saved_by_healing": 0, "avg_step_latency_ms": 1400.0,
               "wall_time_s": 7.1},
  "final_outcome": "Success", "device_events": []
}
```

`run_name` chỉ là basename để web dựng URL `/api/artifacts/<run>/...`.

### 4.2 Cấu hình

| Nguồn | Khóa | Mặc định | Ý nghĩa |
|---|---|---|---|
| env | `VISION_DETECTOR`, `VISION_OCR`, `PLANNER_MODE` | auto | Mặc định backend khi per-step không đặt |
| env | `VISION_SETTLE_MS` | (config chung) | Fallback cho settle_ms |
| env | `ARTIFACTS_DIR` | artifacts | Gốc thư mục bằng chứng |
| per-step | `detector`, `ocr`, `planner` | auto | Đè env theo từng workflow |
| per-step | `verify` | full | full, vision, off |
| per-step | `self_healing` | true | Bật T1..T4 |
| per-step | `chaos` | off | off, theme, layout |
| per-step | `stop_on_failure` | false | Fail một bước thì skip phần còn lại |
| per-step | `reset_device` | true | Reset trạng thái thiết bị trước run |
| per-step | `max_steps` | 12 | Bước vượt quá ghi skipped |
| per-step | `settle_ms` | 300 | Poll chờ UI đứng yên sau action |
| per-step | `user_prompt`, `session` | "", true | Nguồn test case (mục 3.2 bước 1) |

Unit defaults: `timeoutSec: 600`, `maxAttempts: 1` (retry/heal nội bộ, không
retry nguyên run).

## 5. Xử lý lỗi và fallback

| Tình huống | Hành vi (theo code) |
|---|---|
| Không có test case (unit) | Trả Failed + error `no test case provided`, metrics rỗng, không mở device |
| `device.state()` DeviceError | Failed + error `device gateway unreachable`, metrics trên 0 bước; finally vẫn lưu log + close |
| `device.reset()` DeviceError | `log.info` rồi chạy tiếp (reset là optional theo gateway) |
| Parser 0 bước | Failed + error `parser produced no steps` |
| TargetNotFound, self_healing off | Bước failed, root_cause `element not found` |
| TargetNotFound, self_healing on | T1 re-detect -> T2 text match -> T3 VLM; hết 3 tầng vẫn None thì root_cause `element not found after healing` |
| Verify fail, self_healing on | T4 re-plan đúng 1 lần, exclude element cũ, kế thừa expected_state; verify lại; vẫn fail thì root_cause từ checks thất bại |
| DeviceError giữa bước | Bước failed `device gateway error`, run tiếp bước sau |
| Exception bất kỳ giữa bước | `log.exception`, bước failed `internal error: <class>: <msg>`, run tiếp |
| stop_on_failure và một bước failed | Các bước sau ghi skipped root_cause `previous step failed`, break |
| Bước vượt max_steps | Ghi skipped `not executed: max_steps=N exceeded`, kéo completion_rate xuống |
| Chaos trigger DeviceError | chaos_event `ok: false`, run không dừng |
| `device.events()` DeviceError | Bỏ qua, không có device_events |
| OSError khi ghi execution_log | Warning + `artifact_write_error`, result in-memory vẫn trả về |
| Crash trước khi tính metrics | Finally bổ sung metrics từ steps đã có + final_outcome Failed |
| `device.close()` ném lỗi | Nuốt lặng (best-effort cleanup) |

## 6. Kiểm thử và bằng chứng

- `tests/test_vision_core.py::test_metrics_completion_rate_and_healing` cover
  trực tiếp `_metrics`: 4 bước (2 success, 1 failed, 1 skipped) ra
  completion_rate 50.0, heal_attempts 3, steps_saved_by_healing 1,
  avg_step_latency_ms 200.0. Suite 30 unit test pass; các mảnh còn lại của
  vòng lặp (planner, verifier, healer, parser) test riêng theo DD tương ứng.
- Số liệu đo 26/07/2026 (simulator, laptop CPU): E2E 5 bước tiếng Việt 5/5 =
  100% completion, ~1.3-1.5 s/bước, verify chéo VHAL khớp (AC, nhiệt độ,
  Bluetooth). Chaos run đổi theme giữa chừng: 6/6, trong đó 1 bước fail
  verify được tier-4 re-plan cứu; heal_event và chaos_event nằm ngay trong
  execution_log.json của run đó.
- Bằng chứng vật lý: mỗi run một thư mục `artifacts/nav_*` chứa
  `step_NN_before/som/after.png` + `execution_log.json`, đúng ánh xạ mục 7
  của AD (4 output bắt buộc thuộc DD-09/DD-10).

## 7. Giới hạn và hướng mở rộng

- Vòng lặp tuần tự, một thiết bị, một test case mỗi run; chưa có chạy song
  song nhiều case (hiện xử lý bằng nhiều run workflow).
- Tier-4 chỉ retry đúng 1 lần mỗi bước và không quay lại bước trước; chưa có
  backtracking đa bước khi kết quả một bước làm hỏng ngữ cảnh bước sau.
- `chaos_at` cố định giữa run và chỉ 1 sự kiện; có thể mở rộng lịch chaos
  nhiều điểm hoặc random seed để stress test dài.
- `step_progress` chỉ sống ở eager mode; broker mode cần bus ngoài process
  (Redis pub/sub) nếu muốn SSE sub-step khi scale worker.
- History truyền cho planner là chuỗi text phẳng; bước tiếp theo có thể mang
  cấu trúc (element đã tương tác, màn hình đã qua) để plan tốt hơn ở flow dài.
- Metrics chưa tách latency theo pha (perceive/plan/verify); thêm breakdown
  sẽ giúp tối ưu đúng chỗ khi chuyển sang RT-DETR trên GPU.
