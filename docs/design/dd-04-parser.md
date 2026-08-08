# DD-04 — Test Case Parser (Detailed Design)

> Một phần của bộ tài liệu thiết kế Vision-Based UI Navigation Agent.
> Kiến trúc tổng thể: [ad.md](ad.md). Danh mục DD: [README.md](README.md).

## 1. Mục đích và phạm vi

Test Case Parser (Parser agent) nhận một test case viết bằng ngôn ngữ tự nhiên
(tiếng Việt hoặc tiếng Anh, tự do về hình thức) và trả về danh sách bước có
cấu trúc mà `ui_navigator` tiêu thụ:

```
{ goal, steps: [{id, instruction}], expected_outcome, parser: llm|rules }
```

Phục vụ trực tiếp tiêu chí 2 của BTC (task completion rate): tách bước đúng là
điều kiện tiên quyết để navigator chạy đủ và đếm đúng completion rate. Gián
tiếp phục vụ tiêu chí 3 (adaptability) qua quyết định late binding: parser
KHÔNG gắn bước nào với element cụ thể nào, việc grounding diễn ra per-step tại
thời điểm thực thi trong planner (DD-05), trên màn hình như nó đang hiển thị
lúc đó.

Parser KHÔNG làm: không chọn element, không sinh tọa độ, không quyết định
action type (CLICK/INPUT/SWIPE...), không xác minh kết quả. Các việc đó thuộc
DD-05 (Planner), DD-06 (Executor), DD-07 (Verifier).

## 2. Vị trí trong kiến trúc

Là bước đầu tiên của DAG workflow Parse -> Navigate -> Report (ADR-7). Unit
`tc_parser` được orchestrator gọi qua Celery, lõi parse nằm trong
`vision/parser_nl.py`. Navigator nhận output qua template `{{parse.output}}`
và gọi lại `normalize_plan` để tự vệ sinh dữ liệu upstream.

```mermaid
flowchart LR
    IN[Session chat hoac config field] --> TP[tc_parser unit Celery]
    TP --> PN[vision.parser_nl]
    PN -.->|khi co key pool| LLM[LLM API pool]
    TP -->|goal va steps| NAV[ui_navigator]
    NAV -->|normalize_plan| PN
```

## 3. Thiết kế chi tiết

### 3.1 Cấu trúc code

| File | Hàm / hằng chính | Trách nhiệm |
|---|---|---|
| `ai-multi-agent/vision/parser_nl.py` | `parse_test_case(text, mode)` | Entry point: passthrough JSON -> thử LLM -> rules |
| | `_rules_parse(text)` | Đường rules: split marker, bỏ bullet, tách comma-clause |
| | `_split_comma_clauses(part)` | Heuristic tách danh sách phẩy thành lệnh riêng, giữ giá trị trong ngoặc kép |
| | `normalize_plan(data, parser)` / `_normalize` | Sanitizer công khai: ép steps về `{id, instruction}`, loại entry hỏng |
| | `_SPLIT_PATTERN`, `_BULLET_PATTERN` | Regex marker bước và regex bullet/số thứ tự đầu dòng |
| | `_LLM_SYSTEM` | System prompt cho đường LLM: mỗi bước là MỘT thao tác vật lý, giữ nguyên ngôn ngữ gốc, trả về JSON thuần |
| `ai-multi-agent/node/vision/tc_parser.py` | `SPEC` | Khai báo unit tự mô tả: params, defaults (`timeoutSec 90`, `maxAttempts 1`) |
| | `_build_output(input_obj, conf, attempt)` | Chọn nguồn text (session hay config), gọi `parse_test_case`, gắn `raw_input` + `step_count` |
| | `run(payload)` | Celery task `node.tc_parser`, bọc bằng `run_step(..., always_done=True)` |
| `ai-multi-agent/vision/llm.py` | `available()`, `complete()`, `extract_json()` | Key pool: có key thì đường LLM mở; `extract_json` chịu được ```json fence và prose thừa |

### 3.2 Luồng xử lý

```mermaid
flowchart TD
    A[Text test case] --> B{Text rong}
    B -->|co| Z1[Tra ve steps rong kem error]
    B -->|khong| C{Bat dau bang dau ngoac nhon}
    C -->|JSON hop le co steps| Z2[normalize - parser passthrough]
    C -->|khong| D{mode auto hoac llm va co key}
    D -->|co| E[llm.complete voi system prompt Parser]
    E --> F{JSON hop le va steps khac rong}
    F -->|co| Z3[normalize - parser llm kem ten model]
    F -->|khong| G[Rules split]
    D -->|khong| G
    G --> H[Tach theo newline cham phay va connector]
    H --> I[Bo bullet va so thu tu dau dong]
    I --> J[Tach comma-clause ngan]
    J --> Z4[normalize - parser rules]
```

Giải thích từng nhánh (theo `parse_test_case`):

1. Text rỗng: trả về ngay `{steps: [], error: "empty test case", parser: "rules"}`.
2. Passthrough: text bắt đầu bằng `{` và parse được JSON có `steps` là list
   (trường hợp re-run một plan đã parse trước đó) thì chỉ normalize rồi trả
   về, `parser` lấy từ chính data hoặc `"passthrough"`.
3. Đường LLM: chỉ chạy khi `mode` là `auto`/`llm` VÀ `llm.available()` (pool
   `AI_AGENT_KEYS` không rỗng). Gọi `llm.complete(_LLM_SYSTEM, text,
   max_tokens=1200)`, bóc JSON bằng `llm.extract_json`. Kết quả chỉ được chấp
   nhận nếu sau normalize còn ít nhất 1 step; khi đó gắn thêm `model`
   (chuỗi `provider/model`).
4. Đường rules (`_rules_parse`), luôn khả dụng, deterministic, offline:
   - `_SPLIT_PATTERN` tách theo newline, dấu `;`, và connector
     `sau đó / sau do / rồi / roi / tiếp theo / tiep theo / then / and then`
     (cho phép dấu phẩy đứng trước connector).
   - `_BULLET_PATTERN` bỏ bullet (`-`, `*`), số thứ tự (`1.`, `(1)`, `1:`),
     và tiền tố `bước N` / `buoc N` / `step N` ở đầu mỗi phần; bỏ dấu chấm
     cuối câu.
   - `_split_comma_clauses` tách tiếp danh sách phẩy: chỉ tách khi phần đó
     KHÔNG chứa ngoặc kép (kép hoặc đơn) và MỌI clause đều ngắn cỡ câu lệnh
     (tối đa 8 từ, tối thiểu 2 clause). Nhờ đó
     `Mo Climate, bat AC, dat nhiet do 22 do` thành 3 bước, còn
     `Nhap "Hanoi, Vietnam" vao o tim kiem` giữ nguyên 1 bước.
   - `goal` của đường rules là chính text gốc (cắt còn 157 ký tự + `...` nếu
     dài quá 160); `expected_outcome` để rỗng.
5. `_normalize` (dùng chung mọi đường): duyệt `steps`, chấp nhận cả entry là
   string lẫn dict có `instruction`; strip, bỏ entry rỗng hoặc dict thiếu
   `instruction`; đánh lại `id` từ 1. `goal` và `expected_outcome` ép về
   string đã strip.

Phía unit, `_build_output` chọn nguồn text: `take_input_from = "config"` lấy
từ field `test_case`; mặc định `"session"` lấy `input_obj["session_text"]`
(text gõ trong chat), fallback về `test_case` trong config nếu session rỗng.
Output gắn thêm `raw_input` và `step_count` để web render card kết quả.

Phía navigator (`vision/navigator.py`): nếu `test_case` truyền vào là dict
(output của tc_parser qua `{{parse.output}}`) thì gọi
`parser_nl.normalize_plan(test_case, test_case.get("parser", "upstream"))`;
nếu là string thì navigator tự gọi `parse_test_case` với `mode=planner_mode`.
Sau đó cắt `steps` theo `max_steps` (mặc định 12) và log warning nếu bị cắt.

### 3.3 Quyết định thiết kế đáng chú ý

- **Hai đường LLM/rules, rules luôn có mặt**: LLM giỏi văn xuôi lộn xộn, bước
  ngầm định, precondition; rules deterministic, chạy offline, đủ tốt cho test
  case viết chuẩn. Khớp NFR "demo không được chết" và mục rủi ro trong ad.md
  (rules là đường chạy khi mạng yếu). Mọi lỗi LLM đều rơi êm xuống rules,
  không bao giờ chết ở bước parse.
- **Late binding là quyết định quan trọng nhất**: docstring module nói rõ
  step list cố ý giữ ở dạng instruction thuần; grounding sang element cụ thể
  xảy ra per-step trong planner TẠI THỜI ĐIỂM THỰC THI, trên màn hình như nó
  đang hiển thị lúc đó. Đây là lý do agent sống sót khi UI đổi (tiêu chí 3):
  nếu parser bind sớm, mọi thay đổi theme/layout giữa run sẽ vô hiệu toàn bộ
  plan.
- **Heuristic comma-clause có 2 chốt chặn**: chỉ tách khi mọi clause tối đa
  8 từ (tránh băm nát văn xuôi mô tả dài) và tuyệt đối không tách khi có
  ngoặc kép (giữ nguyên giá trị nhập liệu như `"Hanoi, Vietnam"`). Trade-off:
  clause lệnh dài hơn 8 từ sẽ không được tách, chấp nhận để an toàn.
- **`normalize_plan` là hàng rào chống steps malformed**: navigator
  re-normalize JSON upstream vì steps có thể là string trần hoặc entry hỏng
  khi JSON đến từ nơi khác (user sửa tay trong builder, LLM trả thiếu field).
  Test xác nhận `["tap X", {"instruction": "tap Y"}, {"bogus": 1}, ""]` cho
  ra đúng 2 step hợp lệ.
- **Kết quả LLM rỗng bị loại thầm lặng**: nếu LLM trả JSON hợp lệ nhưng 0
  step sau normalize, code không return mà rơi tiếp xuống rules, tránh đưa
  navigator một plan rỗng.
- **Unit khai `always_done=True`**: parser là code tool deterministic, xong
  ngay attempt đầu (`maxAttempts 1`), không đi qua vòng re-ask của
  orchestrator.

## 4. Interface

### 4.1 Input / Output

Chữ ký hàm lõi:

```python
def parse_test_case(text: str, mode: str = "auto") -> dict[str, Any]:
    """mode: auto (LLM if keys exist, else rules) | llm | rules."""

def normalize_plan(data: dict[str, Any], parser: str) -> dict[str, Any]:
```

Output của `parse_test_case` (và của unit, unit gắn thêm 2 field cuối):

```json
{
  "goal": "Mo Climate, bat AC, dat nhiet do ghe lai 22 do...",
  "steps": [
    {"id": 1, "instruction": "Mo Climate"},
    {"id": 2, "instruction": "bat AC"}
  ],
  "expected_outcome": "",
  "parser": "rules",
  "model": "chi co khi parser=llm, dang provider/model",
  "raw_input": "chi o output unit",
  "step_count": 2
}
```

Unit nhận payload chuẩn `run_step`: `{input: {session_text}, config: {...},
attempt}` và trả output bọc `done=true`.

### 4.2 Cấu hình

| Loại | Key | Default | Ý nghĩa |
|---|---|---|---|
| env | `AI_AGENT_KEYS` | rỗng | Key pool LLM; rỗng thì `llm.available()` false, mode auto chạy rules |
| per-step | `take_input_from` | `session` | `session` = text gõ trong chat; `config` = field Test case |
| per-step | `test_case` | rỗng | Text test case khi lấy từ config |
| per-step | `parser_mode` | `auto` | `auto` / `llm` / `rules` |
| SPEC defaults | `timeoutSec` / `maxAttempts` | 90 / 1 | Deterministic tool, 1 attempt |

Khi navigator tự parse chuỗi (không đi qua unit), `mode` lấy từ config
`planner_mode` của navigator.

## 5. Xử lý lỗi và fallback

| Tình huống | Hành vi (theo code) |
|---|---|
| Text rỗng hoặc toàn whitespace | Trả `{steps: [], error: "empty test case", parser: "rules"}`, không raise |
| Text bắt đầu `{` nhưng JSON hỏng | `json.JSONDecodeError` bị nuốt, xử lý tiếp như NL thường |
| JSON hợp lệ nhưng `steps` không phải list | Bỏ qua passthrough, xử lý như NL thường |
| LLM raise (pool cạn, mọi key fail, `extract_json` không bóc được JSON) | `log.info("llm parse failed -> rules")`, rơi xuống rules |
| LLM trả plan 0 step sau normalize | Không return, rơi xuống rules |
| `mode="llm"` nhưng không có key khả dụng | `log.warning`, vẫn chạy rules (không fail) |
| Step entry là string trần | Coerce thành `{id, instruction}` |
| Step entry là dict thiếu `instruction`, hoặc instruction rỗng | Bị loại khỏi steps, các step còn lại đánh lại id liên tục |
| Navigator nhận dict upstream bị sửa tay | `normalize_plan` vệ sinh lại trước khi chạy; steps vượt `max_steps` bị cắt kèm warning |

## 6. Kiểm thử và bằng chứng

Test trong `ai-multi-agent/tests/test_vision_core.py` (bộ 30 test pass,
đo 26/07/2026), nhóm parser gồm 5 test:

| Test | Xác nhận |
|---|---|
| `test_parser_splits_vietnamese_commas_and_connectors` | Câu 1 dòng tiếng Việt có phẩy + `sau do` ra đúng 5 bước, `parser=rules` |
| `test_parser_keeps_quoted_values_intact` | `Nhap "Hanoi, Vietnam" vao o tim kiem` giữ nguyên 1 bước |
| `test_parser_numbered_list` | Danh sách đánh số `1. ... 2. ...` bỏ số, ra 2 bước |
| `test_parser_structured_passthrough` | Input JSON có sẵn steps trả về `parser=passthrough` |
| `test_normalize_plan_handles_malformed_steps` | Steps trộn string, dict hợp lệ, dict hỏng, chuỗi rỗng ra đúng 2 step |

Bằng chứng E2E (26/07/2026, simulator, laptop CPU): test case 5 bước tiếng
Việt được đường rules tách đúng, navigator chạy 5/5 = 100% completion,
~1.3-1.5s mỗi bước; chaos run đổi theme giữa chừng 6/6 với 1 bước được
self-healing T4 cứu, chứng minh chuỗi parse -> late binding -> heal hoạt động
đúng vai trò.

## 7. Giới hạn và hướng mở rộng

- Ngưỡng 8 từ của comma-clause là hằng số cứng: clause lệnh dài hơn (hay gặp
  ở câu tiếng Anh mô tả kỹ) sẽ không được tách; ngược lại văn liệt kê danh từ
  ngắn có thể bị tách nhầm thành "bước". Hướng mở: kiểm tra clause có bắt đầu
  bằng động từ mệnh lệnh (mở/bật/tắt/nhập/tap...) trước khi tách.
- Danh sách connector cố định cho tiếng Việt (có dấu và không dấu) và tiếng
  Anh; ngôn ngữ khác cần bổ sung pattern.
- Đường rules không sinh `expected_outcome` (để rỗng) và `goal` chỉ là text
  gốc cắt ngắn; chỉ đường LLM cho goal/expected_outcome có nghĩa. Reporter
  hiện không phụ thuộc field này nên chấp nhận được.
- Plan tuyến tính thuần: không hỗ trợ điều kiện rẽ nhánh hoặc lặp ("nếu có
  popup thì đóng"). Với đề bài hiện tại, self-healing (DD-08) gánh phần lệch
  kịch bản; mở rộng thật sự cần thêm step type có điều kiện.
- Output LLM chỉ được kiểm ở mức "steps là list khác rỗng"; chưa có schema
  validation sâu hơn (ví dụ giới hạn số bước). Navigator bù bằng `max_steps`.
- Bước "kiểm tra ..." hiện được đối xử như instruction thường, để planner tự
  suy ra action VERIFY; có thể đánh dấu sớm từ lúc parse để verifier có
  expected text tốt hơn.
