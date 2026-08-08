# DD-07 — Verifier (Detailed Design)

> Một phần của bộ tài liệu thiết kế Vision-Based UI Navigation Agent.
> Kiến trúc tổng thể: [ad.md](ad.md). Danh mục DD: [README.md](README.md).

## 1. Mục đích và phạm vi

Verifier trả lời câu hỏi "action vừa thực thi có THỰC SỰ có tác dụng không"
bằng ba họ check độc lập, gộp lại thành một verdict cho mỗi bước (ADR-4
"Data + Vision"):

1. **vision diff**: screenshot before/after phải khác nhau với action gây
   đột biến (bắt "dead tap": tọa độ đúng nhưng UI không phản ứng).
2. **expected text**: `expected_state` mà planner khai ("AC ON", "22.0")
   phải đọc được trên màn hình mới (element re-detect + OCR text).
3. **vehicle signal**: instruction ngụ ý một VHAL property ("bật AC" suy ra
   `HVAC_AC_ON=true`) thì đối chiếu với tầng dữ liệu xe qua gateway. UI hiện
   22.0 VÀ tín hiệu HVAC cũng 22.0 mới coi là đã chứng minh.

Phục vụ trực tiếp tiêu chí 2 (task completion rate: verdict per-step là đầu
vào của `completion_rate`) và gián tiếp tiêu chí 3 (verify fail là trigger
của self-healing tier 4). Mỗi verdict kèm danh sách check chi tiết, là
evidence cho execution log và summary report (2 trong 4 output BTC).

KHÔNG làm: không tự thực thi action hay retry (Navigator DD-09 làm), không
tự heal (DD-08), không detect element (nhận `elements_after` đã perceive
sẵn), không quyết final outcome của cả run.

## 2. Vị trí trong kiến trúc

Navigator gọi `verify()` sau mỗi action (và gọi lần hai cho lần retry sau
tier-4 re-plan). Verifier gọi duy nhất một endpoint gateway
(`DeviceClient.vhal_all`) và tái dùng `norm`, `NUM_RE`, `SYNONYMS` của
planner để hai bên hiểu instruction giống hệt nhau.

```mermaid
flowchart LR
    NAV[ui_navigator DD-09] -->|before, after, plan, elements| VER[vision verifier]
    VER -->|vhal_all| GW[Device gateway DD-01]
    VER -.->|norm, NUM_RE, SYNONYMS| PLN[planner DD-05]
    VER -->|verify_result| NAV
    NAV -->|fail| HEAL[self-healing T4 DD-08]
```

## 3. Thiết kế chi tiết

### 3.1 Cấu trúc code

Toàn bộ nằm trong `ai-multi-agent/vision/verifier.py` (~200 dòng, pure
function trừ 1 call gateway):

| Hàm / hằng | Trách nhiệm |
|---|---|
| `verify(device, before, after, plan, instruction, elements_after, mode)` | entry point: chạy các check, áp luật quyết định, trả `verify_result` |
| `diff_ratio(before, after)` | tỉ lệ pixel thay đổi (grayscale, ngưỡng chênh lệch 12, mask status bar) |
| `_text_visible(expected, elements)` | so `expected_state` với corpus text + state của element sau action |
| `_signal_expectation(instruction)` | map instruction thành `(vhal_key, expected_value)` hoặc `None`, cố ý bảo thủ |
| `_values_equal(actual, expected)` | so giá trị VHAL: bool cast, số tolerance 0.01, còn lại so string |
| `DIFF_CHANGED = 0.0002` | ngưỡng diff 0.02%, calibrated (xem 3.3) |
| `_STATUS_BAND = 0.07` | 7% chiều cao frame phía trên bị mask khỏi diff |
| `check`, `verify_result` (import từ `vision/types.py`) | dựng dict check `{name, passed, detail}` và kết quả `{passed, confidence, method, checks}` |

### 3.2 Luồng xử lý

```mermaid
sequenceDiagram
    autonumber
    participant N as Navigator
    participant V as verify
    participant G as Gateway
    N->>V: before, after, plan, instruction, elements_after, mode
    alt action la CLICK, INPUT, SWIPE
        V->>V: diff_ratio mask status bar, check ui_changed
    end
    alt plan.expected_state co gia tri
        V->>V: _text_visible, check expected_text
    end
    alt mode full va device khac None
        V->>V: _signal_expectation tu instruction
        opt co vhal_key suy ra duoc
            V->>G: vhal_all
            alt key co trong response
                V->>V: _values_equal, check vehicle_signal
            else key vang mat
                V->>V: skip, log info, khong tao check
            end
        end
    end
    V->>V: luat quyet dinh semantic-truoc
    V-->>N: verify_result passed, confidence, method, checks
```

Từng bước:

1. `mutating = plan.action in ("CLICK", "INPUT", "SWIPE")`: chỉ action gây
   đột biến mới cần check `ui_changed`. Bước VERIFY/WAIT bỏ diff vì màn hình
   không được phép đổi.
2. `diff_ratio`: convert grayscale int16, bỏ dải trên `int(h * 0.07)` rồi
   đếm tỉ lệ pixel lệch tuyệt đối > 12. Shape khác nhau trả 1.0 (coi như
   đổi hoàn toàn).
3. `expected_text`: chỉ chạy khi planner có khai `plan.expected_state`.
4. `vehicle_signal`: chỉ chạy khi `mode == "full"` và có `device`; suy ra
   expectation từ instruction, đối chiếu qua `vhal_all()`.
5. Luật quyết định: lọc các check ngữ nghĩa (`expected_text`,
   `vehicle_signal`). Nếu có ít nhất một check ngữ nghĩa thì `passed = all`
   trên riêng nhóm đó (diff không phủ quyết được nữa); nếu không có gì ngữ
   nghĩa thì `passed = all` trên toàn bộ check (thực tế chỉ còn diff); nếu
   không có check nào (bước VERIFY không checkable) thì `passed = True`,
   tin planner.
6. `confidence` = tỉ lệ check pass (0.5 khi không có check nào), `method` =
   tên các check nối bằng dấu cộng, ví dụ `ui_changed+expected_text` (hoặc
   `none`).

### 3.3 Quyết định thiết kế đáng chú ý

- **Semantic quyết định, diff chỉ là lưới cuối**: pixel diff biết "có gì đó
  đổi" nhưng không biết "đổi đúng thứ cần đổi". Khi text hoặc signal check
  được thì chúng quyết; diff một mình chỉ quyết khi không còn gì ngữ nghĩa
  để kiểm. Tránh cả false-pass (animation ngẫu nhiên làm diff cao) lẫn
  false-fail (toggle nhỏ làm diff thấp nhưng text đã xác nhận đúng).
- **Ngưỡng 0.02% calibrated từ đo thật**: một glyph giá trị lật ("22.0"
  thành "20.0") đo được ~0.04% trên frame 1280x800, nên `DIFF_CHANGED`
  đặt 0.0002 để thay đổi nhỏ nhất hợp lệ vẫn vượt ngưỡng với biên độ 2x.
- **Mask status bar 7%**: đồng hồ và nhiệt độ trên status bar tự đổi theo
  thời gian, không được tính là "UI phản ứng với tap của tôi". Không mask
  thì mọi dead tap đều pass diff oan.
- **`_signal_expectation` bảo thủ có chủ đích** (docstring nói rõ): một
  auto-expectation sai sẽ đánh fail bước đúng, nên chỉ map khi instruction
  ngụ ý RÕ RÀNG; "mở Settings" trả `None`. Verb bật/tắt dùng "bat " và
  "tat " kèm khoảng trắng để tránh khớp giữa từ khác sau khi bỏ dấu.
- **Bug thật đã sửa: relative vs absolute cho nhiệt độ**. "Tăng nhiệt độ
  2 độ" từng bị suy thành kỳ vọng `HVAC_TEMPERATURE_SET == 2` và fail bước
  đúng, vì số trong câu là delta chứ không phải target. Fix: gate hai
  chiều, chỉ trả expectation khi có set-verb tuyệt đối ("dat", "set",
  "chinh", "dieu chinh", "de nhiet") VÀ không có verb tương đối ("tang",
  "giam", "increase", "decrease", "raise", "reduce", "lower"); mọi trường
  hợp nhiệt độ khác trả `None`. Fan cũng yêu cầu set-verb tương tự.
- **`_text_visible` khớp word-level, không substring, ở tầng fallback**:
  token "on" không được khớp bên trong "Navigation". Corpus màn hình tách
  thành set từ, đếm >= 60% token của expected (bỏ token 1 ký tự) có mặt
  như từ nguyên vẹn. Trước đó có ba tầng khớp chặt hơn: substring nguyên
  câu trên corpus "text state", pattern "label on|off" so với state của
  element, và so số với tolerance 0.01.

## 4. Interface

### 4.1 Input / Output

Chữ ký thật trong code:

```python
def verify(
    device: DeviceClient | None,
    before: Image.Image,
    after: Image.Image,
    plan: PlanAction,
    instruction: str,
    elements_after: list[dict[str, Any]],
    mode: str = "full",
) -> dict[str, Any]
```

Output là `verify_result(...)` từ `vision/types.py`:

```json
{
  "passed": true,
  "confidence": 1.0,
  "method": "ui_changed+expected_text+vehicle_signal",
  "checks": [
    {"name": "ui_changed", "passed": true, "detail": "1.87% pixels changed"},
    {"name": "expected_text", "passed": true, "detail": "looked for 'AC ON' on screen"},
    {"name": "vehicle_signal", "passed": true, "detail": "HVAC_AC_ON: expected True, got True"}
  ]
}
```

Hàm phụ: `diff_ratio(before, after) -> float`,
`_signal_expectation(instruction) -> tuple[str, Any] | None`,
`_text_visible(expected, elements) -> bool`.

### 4.2 Cấu hình

Verifier không đọc env trực tiếp; mode do Navigator truyền xuống từ
per-step config:

| Nguồn | Key | Giá trị | Ý nghĩa |
|---|---|---|---|
| per-step conf (builder) | `verify` | `full` (mặc định) / `vision` / `off` | `full` = cả 3 lớp; `vision` = bỏ signal check; `off` = Navigator bỏ qua verify hoàn toàn (verifier không được gọi) |
| hằng trong code | `DIFF_CHANGED` | 0.0002 | ngưỡng diff 0.02% |
| hằng trong code | `_STATUS_BAND` | 0.07 | dải status bar bị mask |

## 5. Xử lý lỗi và fallback

| Tình huống | Hành vi (theo code) |
|---|---|
| Screenshot before/after khác shape | `diff_ratio` trả 1.0, check `ui_changed` pass (coi là đổi toàn phần) |
| `mode == "vision"` hoặc `device is None` | bỏ signal check, hai lớp còn lại vẫn chạy |
| Instruction không suy được VHAL expectation | `_signal_expectation` trả `None`, không tạo check `vehicle_signal` |
| VHAL key vắng trong response gateway (máy thật mapping thiếu) | skip check, log info "not reported by gateway"; UNVERIFIABLE chứ không phải fail |
| `vhal_all()` raise (gateway không có VHAL) | bắt `Exception`, log info, skip; không bao giờ làm bước fail |
| Không có check nào chạy (bước VERIFY không checkable) | `passed = True`, `confidence = 0.5`, `method = "none"`: tin planner |
| Giá trị VHAL không cast được sang float khi expected là số | `_values_equal` trả `False` (check fail có evidence, không crash) |
| Verify fail | Navigator nhận verdict và kích tier-4 re-plan một lần rồi verify lại (`verify_retry`), thuộc DD-08/DD-09 |

## 6. Kiểm thử và bằng chứng

Test trong `ai-multi-agent/tests/test_vision_core.py` (thuộc bộ 30 unit
tests pass, đo 26/07/2026):

| Test | Điều được chốt |
|---|---|
| `test_text_visible_matches_label_plus_state` | "AC ON" khớp toggle AC state on, không khớp khi state off |
| `test_text_visible_matches_numeric_value` | "20.0" khớp element hiển thị 20.0, "19.5" thì không |
| `test_text_visible_word_level_no_substring_false_positive` | "bluetooth on" không false-positive nhờ khớp word-level |
| `test_signal_expectation_mappings` | "bat AC" ra `HVAC_AC_ON True`; "tat Bluetooth" ra `BLUETOOTH_ENABLED False`; "dat nhiet do ghe phu 19 do" ra key side right; "mo Settings" ra `None` |
| `test_signal_expectation_relative_temp_is_not_absolute` | "Tăng nhiệt độ lên 2 độ" và "giam nhiet do 1 do" đều `None` (regression cho bug 3.3) |

Bằng chứng E2E (26/07/2026, simulator, laptop CPU): run 5 bước tiếng Việt
5/5 completion, verify chéo VHAL khớp cho AC, nhiệt độ, Bluetooth; chaos
run đổi theme giữa chừng 6/6, trong đó 1 bước verify fail đã được tier-4
cứu, chứng minh vòng verify - heal - verify lại hoạt động.

## 7. Giới hạn và hướng mở rộng

- Mapping VHAL là danh sách cứng ~8 nhóm property (Bluetooth, WiFi, night
  mode, AC, temperature, fan, media); property id trên VDP/CarSky thật có
  thể khác (rủi ro đã ghi trong AD mục 8). Nhánh "absent key = skip" là
  lưới an toàn; bước tiếp theo là load mapping từ config theo từng HMI.
- `diff_ratio` là global ratio: chưa khoanh vùng quanh element vừa tap, nên
  một animation lớn ở nơi khác vẫn có thể che dead tap khi không có check
  ngữ nghĩa. Hướng mở rộng: diff cục bộ theo bbox của target element.
- Mask status bar dùng tỉ lệ cố định 7%; HMI có status bar dày hoặc nằm
  cạnh khác cần tham số hóa theo layout.
- `_signal_expectation` chỉ verify một property mỗi instruction; câu ghép
  ("bật AC và đặt 20 độ") mới kiểm được ý đầu tiên khớp pattern. Có thể
  trả list expectation trong tương lai.
- Ngưỡng 60% token của `_text_visible` là heuristic; expected_state dài do
  LLM sinh ra có thể cần fuzzy matching (edit distance) thay vì set từ.
