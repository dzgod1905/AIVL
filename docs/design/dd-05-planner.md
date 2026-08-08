# DD-05 — Planner: LLM + rules + guardrails (Detailed Design)

> Một phần của bộ tài liệu thiết kế Vision-Based UI Navigation Agent.
> Kiến trúc tổng thể: [ad.md](ad.md). Danh mục DD: [README.md](README.md).

## 1. Mục đích và phạm vi

Planner nhận MỘT instruction (tiếng Việt hoặc Anh) cùng danh sách element đã
detect trên màn hình hiện tại, và trả về đúng MỘT `PlanAction` đã validate.
Đây là lõi chống hallucination của toàn hệ thống (ADR-1): planner chỉ được
chọn element theo số Set-of-Marks, không bao giờ sinh tọa độ pixel.

- Phục vụ tiêu chí BTC số 2 (task completion rate): quyết định đúng element,
  đúng action, đúng số lần bấm. Gián tiếp phục vụ tiêu chí 3: khi không tìm
  thấy target, planner raise `TargetNotFound` để bàn giao cho Self-Healing
  (DD-08) thay vì đoán bừa.
- KHÔNG làm: không detect element (DD-02), không OCR/đánh số SoM (DD-03),
  không gửi lệnh xuống device (DD-06), không verify kết quả (DD-07), không
  tách test case thành nhiều bước (DD-04).

## 2. Vị trí trong kiến trúc

Navigator (DD-09) gọi `plan_next` trong `_run_step` sau khi perception xong.
Planner gọi `vision.llm.complete` (key pool dùng chung với ai_agent) và
`vision.som.element_table` để dựng prompt. Healer (DD-08) tái dùng
`plan_rules`, `norm`, `has_word`, `concepts_in` cho tier T2/T4.

```mermaid
flowchart LR
    NAV[Navigator DD-09] --> PN[plan_next]
    PN --> LLMP[LLM engine _plan_llm]
    PN --> RUL[Rule engine _plan_rules]
    LLMP --> POOL[vision.llm key pool]
    LLMP --> VAL[guardrails _validate]
    VAL -->|invalid| RUL
    RUL -->|TargetNotFound| HEAL[Self-Healing DD-08]
    HEAL -.->|tai dung| RUL
```

## 3. Thiết kế chi tiết

### 3.1 Cấu trúc code

| File | Hàm / lớp chính | Trách nhiệm |
|---|---|---|
| `ai-multi-agent/vision/planner.py` | `plan_next(instruction, elements, history, mode, som_image_b64)` | entry point; mode auto/llm/rules, LLM lỗi thì rơi về rules |
| | `_plan_llm` | dựng prompt SoM (element_table + ảnh SoM tùy chọn), parse JSON, gắn `planner="llm"` |
| | `_validate(action, elements)` | guardrails tất định trên mọi quyết định LLM |
| | `_plan_rules` / `plan_rules` | engine tất định: WAIT, VERIFY, SWIPE, INPUT, value-seeking, toggle, default CLICK |
| | `norm(s)` | lowercase + bỏ dấu tiếng Việt (NFD, đ thành d) |
| | `has_word(q, key)` | substring theo word-boundary trên text đã normalize; public cho healer |
| | `concepts_in(q)` | tra `SYNONYMS` (16 concept Việt + Anh) theo word-boundary |
| | `_plan_value_seek` | intent temp/fan/volume: tính `repeat` từ giá trị hiện tại |
| | `_find_value_element`, `_plus_minus_button` | tìm ô hiển thị số và nút cộng trừ cùng hàng, đúng phía |
| | `_tail_after_verb` | tách text cần gõ sau verb INPUT, cắt stop-word có dấu |
| | `TargetNotFound` | exception mang instruction + target, bàn giao self-healing |
| `ai-multi-agent/vision/llm.py` | `available()`, `complete(system, user, image_b64, max_tokens)` | key pool `AI_AGENT_KEYS`, spread-load + sequential fallback, multimodal cho ảnh SoM |
| | `extract_json(text)` | lấy JSON object đầu tiên (fence hoặc balanced-brace scan) |
| | `LLMUnavailable` | pool rỗng hoặc mọi key fail; caller degrade về rules |
| `ai-multi-agent/vision/types.py` | `PlanAction` (pydantic BaseModel) | schema hợp đồng: action Literal 6 giá trị, repeat 1..30, confidence 0..1 |

### 3.2 Luồng xử lý

```mermaid
flowchart TD
    A[plan_next] --> B{mode auto hoac llm va co key}
    B -->|co| C[_plan_llm: prompt element_table + anh SoM]
    C --> D[llm.complete qua key pool]
    D --> E[extract_json roi PlanAction pydantic]
    E --> F[_validate guardrails]
    F -->|pass| G[tra PlanAction planner llm]
    F -->|ValueError| H[log roi roi ve rules]
    B -->|khong| H
    H --> I[_plan_rules: norm instruction]
    I --> J{match theo thu tu uu tien}
    J --> K[WAIT _WAIT_RE]
    J --> L[VERIFY verb dau cau]
    J --> M[SWIPE co huong]
    J --> N[INPUT quoted hoac tail sau verb]
    J --> O[value-seek temp fan volume tinh repeat]
    J --> P[toggle on off co state]
    J --> Q[default CLICK _best_match]
    Q -->|score duoi 1.0| R[raise TargetNotFound cho DD-08]
```

Diễn giải từng nhánh rules (thứ tự trong `_plan_rules` chính là thứ tự ưu
tiên):

1. **WAIT**: `_WAIT_RE` đòi verb (`cho|doi|wait|sleep`) là whole word và NGAY
   sau là số; đơn vị ms giữ nguyên, `giay/s/sec` nhân 1000, số trần dưới 60
   đọc là giây; clamp 1..30000 ms.
2. **VERIFY**: instruction bắt đầu bằng verb kiểm tra (`kiem tra`, `xac
   nhan`, `verify`...); expected_state lấy từ chuỗi trong ngoặc kép nếu có.
3. **SWIPE**: verb vuốt + từ khóa hướng, default `down`.
4. **INPUT**: value từ chuỗi quoted, không có thì `_tail_after_verb`; field
   là element type `input` qua `_best_match`; không có field thì
   `TargetNotFound`.
5. **Value-seeking**: intent nhiệt độ / quạt / âm lượng. Với verb "dat/set":
   `repeat = round(abs(target - current) / step)` (temp step 0.5, fan/volume
   step 1.0), giá trị hiện tại đọc từ chính element hiển thị số trên màn
   hình; delta 0 thì trả VERIFY thay vì bấm thừa. Nút + hoặc - chọn theo cùng
   hàng với ô số và đúng phía (dx dương cho +, âm cho -), ghế lái lấy ô số
   nửa trái màn hình.
6. **Toggle on/off**: chỉ áp dụng khi element là type `toggle` hoặc có
   `state` on/off (giữ "mo Climate" là tab không rơi nhầm vào nhánh này);
   state đã đúng thì trả VERIFY ("bat AC" khi AC ON), chưa đúng thì CLICK với
   `expected_state` như "AC ON".
7. **Default CLICK**: `_best_match` chấm điểm concept hit + token overlap +
   substring bonus + difflib ratio + prior theo type; dưới ngưỡng 1.0 thì
   raise `TargetNotFound`.

### 3.3 Quyết định thiết kế đáng chú ý

- **LLM chỉ chọn ID, không sinh tọa độ** (Set-of-Marks): prompt chứa bảng
  `element_table` dạng `[7] toggle "AC" state=off center=...` và tùy chọn ảnh
  SoM; mọi reply ngoài không gian Literal của `PlanAction` fail validation.
  Trade-off: LLM không thể thao tác element chưa detect được, nhưng đó chính
  là chủ đích: thà `TargetNotFound` cho healer còn hơn click bừa.
- **Guardrails hai lớp**: pydantic `PlanAction` chặn shape sai (action ngoài
  6 giá trị, repeat ngoài 1..30, validator tự uppercase action), rồi
  `_validate` chặn ngữ nghĩa sai (id không tồn tại trong danh sách hiện tại,
  INPUT rỗng, SWIPE thiếu hướng, WAIT ngoài 0..30s). Mọi lỗi rơi về rule
  engine, device không bao giờ nhận lệnh hallucinate.
- **Bug thật 1 — substring synonym**: "Phát nhạc" sau normalize là "phat
  nhac", chứa "ac", từng kích hoạt concept `ac` và click nhầm AC toggle. Sửa
  bằng `has_word` (regex `(?<!\w)key(?!\w)`) cho mọi phép chứa text, và
  concept ngắn (<= 3 ký tự) phải bằng nguyên một token của label. Test
  `test_substring_synonym_does_not_click_ac_for_media` chốt hành vi.
- **Bug thật 2 — wait-verb collision**: sau khi bỏ dấu, "Đổi" (change) trùng
  "doi" (wait) và "cho" là prefix của "Chọn". Kiểm tra token rời không đủ;
  `_WAIT_RE` đòi verb whole-word đứng NGAY trước số nên "Chọn bài số 2" và
  "Đổi nhiệt độ..." không còn thành bước WAIT no-op. Test
  `test_wait_verb_collisions_do_not_wait` chốt.
- **Bug thật 3 — stop-word có dấu trong INPUT**: `_tail_after_verb` từng
  split raw text bằng stop-word không dấu nên "vào" lọt vào value cần gõ.
  Sửa: tìm vị trí trên tail đã normalize rồi slice tail raw; an toàn index vì
  `norm()` map ký tự 1:1.
- **Value-seeking đọc trạng thái thật thay vì đoán**: repeat tính từ giá trị
  đang hiển thị trên màn hình, nên "dat nhiet do ghe lai 20" từ 22.0 ra đúng
  4 lần bấm trừ, và trùng target thì VERIFY. LLM cũng được prompt đọc
  state/value trước khi quyết định, nhưng đường rules là chỗ bảo đảm tất
  định.

## 4. Interface

### 4.1 Input / Output

Chữ ký thật trong code:

```python
def plan_next(
    instruction: str,
    elements: list[dict[str, Any]],       # element() dict tu DD-02/DD-03
    history: list[str] | None = None,     # 5 dong gan nhat vao prompt LLM
    mode: str = "auto",                   # auto | llm | rules
    som_image_b64: str | None = None,     # anh SoM PNG cho multimodal
) -> PlanAction                           # raise TargetNotFound khi khong ground duoc
```

Output là `PlanAction` (pydantic, `vision/types.py`):

```json
{
  "thought": "toggle [7] AC -> on",
  "action": "CLICK",
  "target_element_id": 7,
  "value": null,
  "swipe_direction": null,
  "repeat": 1,
  "expected_state": "AC ON",
  "confidence": 0.85,
  "planner": "rules"
}
```

`action` thuộc {CLICK, SWIPE, INPUT, WAIT, VERIFY, DONE}; `repeat` 1..30;
`planner` ghi engine đã quyết định (`rules` | `llm` | `heal_t<N>` khi healer
tạo action). `expected_state` là hợp đồng với Verifier (DD-07).

### 4.2 Cấu hình

| Biến env | Default | Ý nghĩa |
|---|---|---|
| `PLANNER_MODE` | `auto` | auto = LLM khi có key, guardrails + fallback rules; `llm`; `rules` |
| `AI_AGENT_KEYS` | rỗng | JSON array key pool (provider anthropic hoặc openai, api_key, base_url, model); rỗng thì `llm.available()` False, chạy thuần rules |
| `AI_AGENT_MAX_TOKENS` | 1024 | trần token completion; `_plan_llm` override 700 |
| `AI_AGENT_HTTP_TIMEOUT` | 60 | timeout giây mỗi HTTP call tới provider |

Per-step: builder truyền `conf["planner"]` trong unit `ui_navigator`
(DD-09/DD-11), đè lên `PLANNER_MODE` cho từng workflow.

## 5. Xử lý lỗi và fallback

| Tình huống | Hành vi (theo code) |
|---|---|
| Không có key (`AI_AGENT_KEYS` rỗng) | `llm.available()` False, `plan_next` đi thẳng `_plan_rules`, không có network call |
| Một key fail (HTTP lỗi, completion rỗng) | `llm.complete` log warning và thử key kế tiếp trong pool (spread-load từ vị trí random) |
| Mọi key fail | `LLMUnavailable` bắt ở `plan_next`, log `llm planner failed -> rules`, rơi về rule engine |
| LLM trả prose lẫn JSON hoặc fence | `extract_json` quét fence rồi balanced-brace; không parse được thì ValueError, rơi về rules |
| LLM trả action ngoài Literal, repeat > 30 | pydantic ValidationError khi dựng `PlanAction`, rơi về rules |
| LLM chọn `target_element_id` không tồn tại | `_validate` raise ValueError, rơi về rules |
| INPUT thiếu value, SWIPE thiếu hướng, WAIT phi số hoặc ngoài 0..30s | `_validate` raise ValueError, rơi về rules |
| Rules không tìm thấy element (score < 1.0), thiếu input field, thiếu ô giá trị hoặc nút cộng trừ | raise `TargetNotFound`; Navigator bắt và giao Self-Healing T1..T4 (DD-08); nếu `self_healing` tắt thì bước Failed với root_cause `element not found` |
| LLM tự raise `TargetNotFound` | re-raise nguyên vẹn (không nuốt vào nhánh fallback) để healer xử lý |
| WAIT quá dài từ user ("wait 90 s") | rules clamp 30000 ms thay vì fail |

## 6. Kiểm thử và bằng chứng

Test trong `ai-multi-agent/tests/test_vision_core.py` (thuộc bộ 30 unit
tests pass ngày 26/07/2026):

| Test | Chốt hành vi |
|---|---|
| `test_norm_strips_vietnamese_diacritics` | "Điều hòa" -> "dieu hoa" |
| `test_toggle_off_to_on_clicks_with_expected_state` | CLICK đúng `ac_toggle`, expected_state "AC ON" |
| `test_toggle_already_on_verifies_instead_of_clicking` | state đã đúng -> VERIFY, không bấm thừa |
| `test_set_temperature_computes_repeat_from_current_value` | 22.0 -> 20.0 ra repeat 4, đúng nút trừ ghế lái |
| `test_set_temperature_already_at_target_verifies` | delta 0 -> VERIFY |
| `test_open_screen_clicks_matching_tab` | "mo Settings" click tab `nav_settings` |
| `test_unknown_target_raises_target_not_found` | "bat che do massage ghe" -> TargetNotFound |
| `test_wait_parses_seconds`, `test_wait_unit_suffix_and_clamp` | "cho 2 giay" = 2000ms; 90s clamp 30000 |
| `test_wait_verb_collisions_do_not_wait` | "Chọn...", "Đổi..." không thành WAIT (bug thật) |
| `test_substring_synonym_does_not_click_ac_for_media` | "Phát nhạc" không click AC (bug thật) |
| `test_accented_stopword_stripped_from_typed_text` | "Nhập FPT Tower vào ô tìm kiếm" -> gõ "FPT Tower" |
| `test_plan_action_clamps_repeat` | repeat 99 fail validation pydantic |

Bằng chứng E2E (26/07/2026, simulator, laptop CPU): 5/5 bước tiếng Việt
hoàn thành = 100%, ~1.3-1.5s/bước (đường rules, không mạng), verify chéo
VHAL khớp cho AC, nhiệt độ, Bluetooth. Chaos run 6/6 với 1 bước được T4
re-plan cứu, chứng tỏ đường bàn giao TargetNotFound -> healer hoạt động.

## 7. Giới hạn và hướng mở rộng

- Lexicon `SYNONYMS` mới phủ ~16 concept của HMI simulator; màn hình VDP
  thật cần bổ sung synonym (chi phí thấp: thêm entry, matching đã
  accent-insensitive và word-boundary sẵn).
- Rule engine chọn 1 action mỗi lần gọi và không nhìn history; instruction
  đa ý ("bật AC rồi tăng nhiệt độ") phải được Parser (DD-04) tách trước.
  Đường LLM có history 5 dòng nhưng chưa dùng để tránh lặp vô hạn.
- `_plus_minus_button` chỉ nhận label text đúng "+" hoặc "-"; nút tăng giảm
  dạng icon không chữ (chevron) sẽ TargetNotFound và phải nhờ healer T3 VLM.
- `_find_value_element` cho volume nhận số 1-2 chữ số bất kỳ khi không có
  label Volume gần đó; màn hình nhiều con số trần có thể chọn nhầm ô.
- LLM path chưa được đo riêng trên benchmark nội bộ (E2E hiện đo đường
  rules); bước tiếp theo: bật key pool trong chaos run để so completion rate
  và latency llm vs rules, và thêm cache prompt cho element_table dài.
