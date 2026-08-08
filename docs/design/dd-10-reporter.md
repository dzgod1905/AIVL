# DD-10 — Reporter (4 output BTC) (Detailed Design)

> Một phần của bộ tài liệu thiết kế Vision-Based UI Navigation Agent.
> Kiến trúc tổng thể: [ad.md](ad.md). Danh mục DD: [README.md](README.md).

## 1. Mục đích và phạm vi

Reporter gom toàn bộ kết quả một run của `ui_navigator` (DD-09) thành đúng 4
output bắt buộc của BTC, dưới dạng `report.html` + `report.md` nằm trong
artifacts dir của run, kèm một summary gọn làm step output cho workflow.

Ánh xạ 4 output bắt buộc sang section của report (đúng theo docstring
`vision/reporter.py`):

| Output bắt buộc (BTC) | Section trong report |
|---|---|
| Step-by-Step Execution Log | Per-step card (action, element, adb command, checks, timings) trong HTML; bảng Execution log trong Markdown; tham chiếu `execution_log.json` do Navigator ghi |
| Final Task Outcome | Banner Success / Failed (card đầu tiên) |
| Visual State Capture | Ảnh before / Set-of-Marks / after mỗi bước, nhúng thẳng vào HTML dạng base64 |
| Comprehensive Summary | Cards metrics (completion rate, heal attempts, latency, wall time) + executive summary + danh sách failed steps với root cause |

Phục vụ trực tiếp yêu cầu "4 output bắt buộc" và gián tiếp cả 3 tiêu chí chấm:
report là nơi giám khảo nhìn thấy detection (ảnh SoM, backend detector),
completion rate, và heal events / chaos events.

KHÔNG làm: Reporter không chạy lại bước nào, không tự sinh root cause từ ảnh
(root cause đến từ Navigator, xem 3.3), không ghi `execution_log.json` (việc
của Navigator qua `vision/artifacts.py`), không phục vụ file qua HTTP (web
artifacts proxy làm, DD-11).

## 2. Vị trí trong kiến trúc

Là unit cuối của DAG Parse -> Navigate -> Report (ADR-7). Orchestrator gọi
Celery task `node.report_generator` với prompt được wire `{{navigate.output}}`;
unit gọi thư viện lõi `vision.reporter.build_report`; reporter tùy chọn gọi
LLM key pool và ghi file vào artifacts dir. Web đọc report qua artifacts proxy.

```mermaid
flowchart LR
    NAV[ui_navigator DD-09] -->|nav result JSON| RG[report_generator unit]
    RG --> REP[vision.reporter build_report]
    REP -.->|optional| LLM[LLM key pool]
    REP --> ART[artifacts run dir]
    WEB[web artifacts proxy DD-11] --> ART
```

## 3. Thiết kế chi tiết

### 3.1 Cấu trúc code

| File | Hàm / lớp chính | Trách nhiệm |
|---|---|---|
| `ai-multi-agent/vision/reporter.py` | `build_report(nav, use_llm_summary)` | Entry point: gom failed steps, sinh summary, ghi `report.md` + `report.html`, trả dict summary |
| | `_safe_run_dir(nav)` | Chọn thư mục ghi report an toàn (containment check dưới `ARTIFACTS_DIR`) |
| | `_summary_text(nav, failed, use_llm)` | Executive summary: template deterministic, LLM polish nếu có |
| | `_markdown(...)` | Render `report.md`: header metrics, bảng execution log, failed steps, chaos events |
| | `_html(...)` | Render `report.html` tự chứa: cards, chaos banner, per-step card, footer config |
| | `_img_tag(path, caption)` | Đọc PNG, encode base64, trả `<figure>`; trả chuỗi rỗng nếu thiếu file |
| | `_CSS` | Stylesheet inline, không phụ thuộc CDN |
| `ai-multi-agent/node/vision/report_generator.py` | `SPEC` | Khai unit `report_generator` (category vision): params `user_prompt`, `use_llm_summary`; defaults `timeoutSec 120`, `maxAttempts 1` |
| | `_parse_nav(raw)` | Parse nav output: `json.loads` trước, fallback `ast.literal_eval` cho legacy Python repr |
| | `_build_output(input_obj, conf, attempt)` | Validate nav rồi ủy quyền `build_report` |
| | `run(payload)` | Celery task `node.report_generator`, chạy qua `run_step` với `always_done=True` |

### 3.2 Luồng xử lý

```mermaid
sequenceDiagram
    autonumber
    participant O as Orchestrator
    participant RG as report_generator
    participant R as reporter
    participant L as LLM pool
    participant FS as artifacts dir
    O->>RG: payload voi prompt la nav output
    RG->>RG: _parse_nav json roi literal_eval
    RG->>R: build_report nav va use_llm_summary
    R->>R: _safe_run_dir containment check
    R->>R: loc steps status failed kem root_cause
    R->>R: dung template summary tu metrics
    opt use_llm va llm available
        R->>L: complete voi max_tokens 300
        L-->>R: 2 den 4 cau hoac exception
    end
    R->>FS: ghi report.md
    R->>FS: ghi report.html anh nhung base64
    R-->>RG: dict final_outcome completion_rate summary failed_steps paths
    RG-->>O: step output
```

Giải thích từng bước:

1. Unit nhận `input_obj["prompt"]` là chuỗi render từ `{{navigate.output}}`.
2. `_parse_nav` thử JSON trước; nếu fail thử `ast.literal_eval` (an toàn, không
   `eval`) vì cách render prompt cũ từng đưa xuống Python repr.
3. `build_report` gọi `_safe_run_dir`: chỉ chấp nhận `nav["artifacts_dir"]`
   khi `os.path.commonpath([base, full]) == base` với `base =
   artifacts.base_dir()` và path thực sự là directory; ngược lại tạo run dir
   mới `report_*` bằng `artifacts.new_run_dir(prefix="report")`.
4. Gom `failed_steps`: mọi step `status == "failed"` kèm `index`,
   `instruction`, `root_cause` (default `"unknown"`).
5. `_summary_text` luôn dựng câu template từ `metrics` (goal, outcome,
   succeeded/total, completion_rate, heal_attempts, steps_saved_by_healing,
   avg_step_latency_ms) và nối danh sách failure. Nếu `use_llm` và
   `llm.available()`, gọi `llm.complete` với system prompt yêu cầu 2-4 câu và
   giữ nguyên ngôn ngữ của test goal (tiếng Việt giữ tiếng Việt); reply rỗng
   hoặc exception thì trả về template.
6. Ghi `report.md` rồi `report.html` (UTF-8) vào run dir. HTML nhúng ảnh
   before / SoM / after mỗi bước qua `_img_tag`; ảnh after ưu tiên
   `after_retry` (ảnh sau lần verify retry) rồi mới tới `after`; verify hiển
   thị `verify_retry` trước `verify` theo cùng logic.
7. Trả dict summary; `run_name` (basename của run dir) để web dựng link
   `/api/artifacts/<run_name>/report.html`.

### 3.3 Quyết định thiết kế đáng chú ý

- `report.html` tự chứa hoàn toàn: ảnh inline base64, CSS inline, không CDN.
  Docstring nêu rõ lý do: mở được ở bất kỳ đâu (USB, laptop máy chiếu, đính
  kèm bài nộp). Trade-off là file HTML lớn (mỗi PNG full-res thành base64,
  phình ~33%); chấp nhận vì đây là deliverable nộp một lần, có `loading="lazy"`
  giảm chi phí render.
- `_safe_run_dir` chống ghi ra ngoài artifacts dir: nav JSON đi qua wire
  `{{navigate.output}}` nên về nguyên tắc là dữ liệu không tin cậy (partial
  hoặc foreign JSON); nếu `artifacts_dir` trỏ ra ngoài thì report sẽ bị ghi
  vào CWD của worker hoặc path tùy ý. Containment check bằng
  `os.path.commonpath` (bắt cả `ValueError` khi khác ổ đĩa trên Windows) và
  degrade sang run dir mới thay vì raise, để report luôn được sinh ra.
- Executive summary hai tầng: template deterministic luôn có trước, LLM chỉ
  "polish". Demo mất mạng hoặc hết key vẫn có summary đúng số liệu; LLM
  không được bịa số vì input của nó chính là câu template đã chứa metrics.
- Root cause không sinh ở Reporter mà tổng hợp ở Navigator:
  `vision/navigator.py::_root_cause_from_verify` ghép các check fail của
  `verify_retry` hoặc `verify` thành chuỗi `"verification failed: name
  (detail); ..."`; các nhánh khác gán `"element not found..."`, `"device
  gateway error..."`, `"internal error..."`, `"previous step failed"`. Reporter
  chỉ thu thập và trình bày, nên root cause luôn khớp 1-1 với evidence trong
  verify checks hiển thị ngay phía trên nó.
- Mọi chuỗi động đi qua `html.escape` khi render HTML (instruction, thought,
  OCR text, LLM detail): text từ màn hình hoặc LLM không thể inject markup
  vào report.
- Unit chạy `always_done=True` và `maxAttempts 1`: report là bước chốt, kể cả
  khi nav output không parse được thì step vẫn kết thúc với output chứa
  `error` thay vì retry vô ích hay treo workflow.

## 4. Interface

### 4.1 Input / Output

Chữ ký thật:

```python
def build_report(nav: dict[str, Any], use_llm_summary: bool = True) -> dict[str, Any]
```

Input `nav` là nav result của DD-09 (các key được đọc: `goal`,
`final_outcome`, `metrics`, `steps[]` với `plan`, `executed`, `perception`,
`verify` / `verify_retry`, `heals`, `screenshots`, `root_cause`, `latency_ms`,
`chaos_events`, `device`, `config_used`, `parser`, `artifacts_dir`). Mọi key
đều đọc bằng `.get` với default, nav thiếu field không làm crash.

Output:

```json
{
  "final_outcome": "Success | Failed",
  "completion_rate": 100.0,
  "summary_text": "...",
  "failed_steps": [{"step": 3, "instruction": "...", "root_cause": "..."}],
  "report_html": "<abs path>/report.html",
  "report_md": "<abs path>/report.md",
  "artifacts_dir": "<abs path run dir>",
  "run_name": "nav_20260726_...",
  "metrics": {"completion_rate": 100.0, "heal_attempts": 0, "...": "..."}
}
```

### 4.2 Cấu hình

| Loại | Key | Ý nghĩa |
|---|---|---|
| Env | `ARTIFACTS_DIR` | Gốc chứa mọi run dir; `_safe_run_dir` chỉ cho phép ghi bên dưới đây |
| Env | LLM key pool (qua `vision/llm.py`) | Không có key thì `llm.available()` False, summary dùng template |
| Per-step param | `user_prompt` (required) | Wire `{{navigate.output}}`, chuỗi nav result |
| Per-step param | `use_llm_summary` (boolean, default true) | Bật/tắt LLM polish cho executive summary |
| Unit defaults | `timeoutSec 120`, `maxAttempts 1` | Trong `SPEC["defaults"]` |

## 5. Xử lý lỗi và fallback

| Tình huống | Hành vi (theo code) |
|---|---|
| Prompt rỗng hoặc không parse được (không phải JSON, không phải literal dict) | `_build_output` trả `{"error": "no navigator output wired in ..."}`; step vẫn done (`always_done=True`) |
| Prompt là Python repr thay vì JSON (legacy) | `ast.literal_eval` parse an toàn, run tiếp bình thường |
| `nav["artifacts_dir"]` thiếu, không tồn tại, hoặc trỏ ra ngoài `ARTIFACTS_DIR` (kể cả khác ổ đĩa gây `ValueError`) | `_safe_run_dir` tạo run dir mới prefix `report`, report vẫn được ghi |
| `llm.available()` False, reply rỗng, hoặc `llm.complete` raise | Log info rồi dùng câu template; không fail run |
| Screenshot path thiếu, không tồn tại, hoặc `OSError` khi đọc | `_img_tag` trả chuỗi rỗng, card bước đó chỉ mất ảnh, report vẫn hợp lệ |
| Step thiếu `plan` / `verify` / `heals` / `metrics` | Mọi truy cập qua `.get` với default (`-`, `0`, `unknown`), render tiếp |
| Step failed không có `root_cause` | Hiển thị `"unknown"` trong failed_steps |

## 6. Kiểm thử và bằng chứng

- `ai-multi-agent/tests/test_vision_core.py` (30 tests, pass) tập trung vào
  lõi quyết định (planner, verifier, healer...); hiện KHÔNG có unit test
  riêng cho `reporter.py` / `report_generator.py`. Reporter được kiểm bằng
  E2E: mỗi run thật đều sinh `report.html` + `report.md` và được mở kiểm tra
  bằng mắt.
- Bằng chứng E2E (26/07/2026, simulator, laptop CPU): run 5 bước tiếng Việt
  5/5 = 100% completion, report hiển thị đúng completion rate, latency
  ~1.3-1.5 s/bước và các check VHAL (AC, nhiệt độ, Bluetooth) trong section
  verification.
- Chaos run đổi theme giữa chừng: 6/6 bước, report hiển thị chaos banner
  (Adaptability event) và heal card tier 4 cho bước được self-healing cứu,
  đúng vai trò bằng chứng cho tiêu chí 3.
- Executive summary đã kiểm cả hai nhánh: có LLM key (2-4 câu giữ tiếng Việt)
  và không key (template đủ số liệu).

## 7. Giới hạn và hướng mở rộng

- Chưa có unit test cho reporter: nên bổ sung test cho `_safe_run_dir`
  (foreign path, khác ổ đĩa, path không tồn tại) và `_parse_nav` vì đây là
  hai chỗ nhận input không tin cậy.
- HTML nhúng base64 full-res nên run dài (nhiều chục bước) sẽ cho file rất
  lớn; hướng mở rộng: tùy chọn downscale ảnh nhúng hoặc chế độ "link ảnh"
  khi report được phục vụ qua artifacts proxy.
- Root cause hiện là chuỗi ghép từ verify checks của Navigator, chưa phân
  loại (locator / timing / device / assertion); có thể thêm bước LLM phân
  loại root cause để summary sâu hơn.
- `report.md` không nhúng ảnh (chỉ HTML có Visual State Capture đầy đủ);
  chấp nhận vì Markdown là bản đọc nhanh, HTML là deliverable chính.
- Reporter đọc `execution_log.json` gián tiếp qua nav dict chứ không đọc file;
  nếu tương lai muốn report lại một run cũ từ đĩa cần thêm đường nạp từ
  `artifacts/<run>/execution_log.json`.
