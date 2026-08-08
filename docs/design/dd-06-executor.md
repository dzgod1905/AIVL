# DD-06 — Executor (Detailed Design)

> Một phần của bộ tài liệu thiết kế Vision-Based UI Navigation Agent.
> Kiến trúc tổng thể: [ad.md](ad.md). Danh mục DD: [README.md](README.md).

## 1. Mục đích và phạm vi

Executor nhận một `PlanAction` đã qua guardrails (DD-05) và biến nó thành các
lời gọi REST tới device gateway (DD-01): tap, swipe, input text. Mỗi hành động
đều được ghi lại kèm chuỗi lệnh adb tương đương, nên execution log đọc như một
transcript thiết bị thật:

```
input tap 595 456        (x2)
input text "FPT Tower"
input swipe 640 480 640 280 300
```

Phục vụ tiêu chí BTC: **task completion rate** (thực thi đúng, kể cả repeat
nhiều lần cho stepper nhiệt độ) và output bắt buộc **Step-by-Step Execution
Log** (trường `commands` là bằng chứng hành động).

Executor KHÔNG làm:

- Không reasoning, không chọn element, không sinh tọa độ từ suy luận. Đây là
  triết lý TEX "AI decides, automation executes": mọi quyết định nằm ở
  planner, executor chỉ dịch quyết định thành lệnh một cách deterministic.
- Không verify kết quả (việc của verifier, DD-07), không tự retry hay heal
  (việc của navigator + healer, DD-08, DD-09).
- Không nói chuyện HTTP trực tiếp: mọi I O thiết bị đi qua `DeviceClient`
  (module duy nhất chạm gateway, theo ADR-6).

## 2. Vị trí trong kiến trúc

Navigator (`vision/navigator.py::_run_step`) gọi `execute()` sau khi planner
trả về `PlanAction`, rồi gọi tiếp `device.wait_settled()` để chờ UI ổn định
trước khi chụp ảnh AFTER. Nhánh retry tier-4 của self-healing cũng gọi lại
đúng `execute()` này. Executor chỉ gọi `DeviceClient`.

```mermaid
flowchart LR
    NAV[Navigator per-step loop] -->|PlanAction + elements| EX[executor.execute]
    EX -->|tap swipe text| DC[DeviceClient]
    NAV -->|wait_settled| DC
    DC -->|REST device contract| GW[automation-server gateway]
    EX -->|record commands results| NAV
```

## 3. Thiết kế chi tiết

### 3.1 Cấu trúc code

| File | Hàm / lớp | Trách nhiệm |
|---|---|---|
| `vision/executor.py` | `execute(device, action, elements)` | Dispatch theo `action.action`; trả về execution record `{action, target?, commands[], results[]}` |
| `vision/executor.py` | `_flag_rejections(rec)` | Quét `results[]`, gom mọi phản hồi `ok: false` của gateway vào `rec["device_rejected"]` |
| `vision/executor.py` | `_REPEAT_GAP_S = 0.12` | Khoảng nghỉ giữa các tap lặp lại để UI kịp áp từng increment |
| `vision/device.py` | `DeviceClient.tap / swipe / input_text` | POST `/device/tap`, `/device/swipe`, `/device/text`; kèm Bearer token nếu cấu hình |
| `vision/device.py` | `DeviceClient.state` | GET `/device/state`, dùng lấy width height cho SWIPE |
| `vision/device.py` | `DeviceClient.wait_settled(settle_ms, max_wait_ms=2000)` | Poll screenshot tới khi 2 frame liên tiếp gần giống nhau (pixel-diff tolerance), navigator gọi ngay sau execute |
| `vision/device.py` | `DeviceError` | Gateway unreachable hoặc HTTP error; nổi lên run log qua navigator |

### 3.2 Luồng xử lý

```mermaid
flowchart TD
    A[PlanAction] --> B{action type}
    B -->|VERIFY hoac DONE| C[ghi no device action, return]
    B -->|WAIT| D[sleep value ms, ghi sleep ms]
    B -->|SWIPE| E[GET device state lay w h]
    E --> F[tinh toa do swipe 25 phan tram tu tam]
    F --> G[POST swipe 300ms, ghi input swipe]
    B -->|CLICK hoac INPUT| H{target_element_id co trong elements}
    H -->|khong| I[raise ValueError]
    H -->|co| J[ghi target: id type text center bbox source]
    J --> K{CLICK}
    K -->|CLICK| L[tap N lan, nghi 120ms giua moi lan]
    K -->|INPUT| M[tap focus, nghi 120ms, POST text]
    L --> N[_flag_rejections]
    M --> N
    N --> O[return record]
```

Giải thích từng nhánh (đúng theo code):

1. `VERIFY` và `DONE` không chạm thiết bị: record chỉ ghi `"(no device
   action)"` để log vẫn đủ dòng cho mọi bước.
2. `WAIT`: `action.value` là số ms (mặc định `"500"` nếu thiếu), sleep rồi ghi
   `sleep {ms}ms`.
3. `SWIPE`: lấy `width`/`height` từ `device.state()` (fallback 1280x800),
   swipe từ tâm màn hình với span 25 phần trăm chiều tương ứng, duration
   300 ms; hướng mặc định `down` nếu planner không ghi `swipe_direction`.
4. `CLICK`/`INPUT` cần grounding: tìm element có `element_id ==
   action.target_element_id` trong danh sách hiện tại. Không thấy thì raise
   `ValueError` (planner đã guard upstream, đây là belt-and-braces).
   Record ghi lại `target` đầy đủ (id, type, text, center, bbox, `source`
   của detector) để report truy vết được đã bấm vào cái gì và tin từ đâu.
5. `CLICK` lặp `action.repeat` lần (pydantic clamp 1..30), nghỉ
   `_REPEAT_GAP_S = 0.12s` giữa các lần (không nghỉ sau lần cuối); log gộp
   một dòng `input tap x y    (xN)`.
6. `INPUT` là chuỗi 2 lệnh: tap để focus field, nghỉ 120 ms, rồi gửi text;
   log 2 dòng `input tap` + `input text "..."`.
7. `_flag_rejections` chạy cuối nhánh CLICK và INPUT: mọi result là dict có
   `ok: false` được gom message lỗi (hoặc `"rejected"`) vào
   `rec["device_rejected"]`.
8. Action string ngoài tập hỗ trợ: raise `ValueError` (thực tế không xảy ra
   vì `PlanAction.action` là `Literal` đã validate).

Sau khi `execute()` trả về, navigator gọi `device.wait_settled(settle_ms)`:
poll screenshot mỗi `settle_ms`, convert grayscale, tính tỷ lệ pixel có chênh
lệch tuyệt đối lớn hơn 12; nếu dưới 0.1 phần trăm pixel thay đổi giữa 2 frame
liên tiếp thì coi là ổn định và return sớm, chặn trên `max_wait_ms = 2000`.

### 3.3 Quyết định thiết kế đáng chú ý

- **Deliberately dumb**: executor không có nhánh if nào dựa trên nội dung màn
  hình hay ngữ nghĩa instruction. Deterministic tuyệt đối giúp (a) test
  planner tách rời bằng pure function, (b) khi bước sai thì root cause chỉ có
  thể ở plan hoặc thiết bị, không bao giờ ở tầng thực thi.
- **Repeat với gap 120 ms** thay vì tap dồn dập: comment trong code nêu rõ lý
  do, một temperature stepper nuốt event khi tap quá nhanh sẽ làm sai phép
  toán `repeat` mà planner đã tính (ví dụ 4 lần bấm trừ để từ 22.0 về 20.0
  độ). Trade-off: bước repeat N tốn thêm (N-1) x 120 ms, chấp nhận được so
  với rủi ro sai trạng thái.
- **Log lệnh adb tương đương** dù backend là simulator: giám khảo đọc log
  như transcript `adb shell input`, và khi chuyển `DEVICE_BACKEND=adb` thì
  hành vi log không đổi. Repeat gộp một dòng có suffix `(xN)` thay vì N dòng
  để log gọn mà vẫn trung thực.
- **`_flag_rejections` thay vì im lặng**: gateway có thể từ chối action với
  `ok: false` (ví dụ gửi text khi không có field nào focus). Docstring nói
  thẳng: verification đằng nào cũng fail, nhưng `device rejected: ...` mới là
  root cause trung thực, không phải một "success" giả rồi đổ lỗi cho verify.
  Đây là nguyên tắc evidence-first của AD mục 1.3.
- **`wait_settled` dùng pixel-diff tolerance, không so byte**: docstring ghi
  rõ một đồng hồ đang chạy hay con trỏ nhấp nháy sẽ khiến 2 frame không bao
  giờ bằng nhau từng byte, làm MỌI bước phải trả đủ `max_wait_ms`. Ngưỡng
  hiện tại: pixel đổi khi chênh grayscale > 12, frame ổn định khi < 0.1 phần
  trăm pixel đổi.
- **SWIPE lấy kích thước màn hình runtime** từ `/device/state` thay vì
  hardcode: cùng code chạy đúng trên simulator 1280x800 lẫn màn hình thật có
  resolution khác.

## 4. Interface

### 4.1 Input / Output

Chữ ký thật trong code:

```python
def execute(device: DeviceClient, action: PlanAction,
            elements: list[dict[str, Any]]) -> dict[str, Any]:
    """Returns an execution record: {action, target?, commands[], results[]}."""
```

Input `PlanAction` (pydantic, `vision/types.py`): `action` thuộc
`{CLICK, SWIPE, INPUT, WAIT, VERIFY, DONE}`, `target_element_id`, `value`,
`swipe_direction`, `repeat` (1..30). Input `elements` là danh sách element
dict hiện tại (Set-of-Marks) mà `target_element_id` trỏ vào.

Output record (nhúng vào step record của navigator dưới key `executed` hoặc
`executed_retry`):

```json
{
  "action": "CLICK",
  "target": {"element_id": 7, "type": "button", "text": "-",
             "center": [595, 456], "bbox": [571, 432, 48, 48],
             "source": "heuristic"},
  "commands": ["input tap 595 456    (x4)"],
  "results": [{"ok": true}, {"ok": true}, {"ok": true}, {"ok": true}],
  "device_rejected": ["..."]
}
```

`device_rejected` chỉ xuất hiện khi có ít nhất một result `ok: false`.

### 4.2 Cấu hình

| Loại | Tên | Mặc định | Vai trò |
|---|---|---|---|
| env | `AUTOMATION_SERVER_URL` | `http://localhost:8002` | Base URL gateway mà `DeviceClient` gọi |
| env | `AUTOMATION_API_TOKEN` | rỗng (tắt) | Bearer token gửi kèm mọi request gateway |
| env | `VISION_SETTLE_MS` | `300` | Chu kỳ poll của `wait_settled` sau mỗi action |
| per-step | `settle_ms` | đè `VISION_SETTLE_MS` | Chỉnh riêng từng workflow trong builder |
| hằng code | `_REPEAT_GAP_S` | `0.12` | Gap giữa các tap lặp lại |
| hằng code | `wait_settled.max_wait_ms` | `2000` | Chặn trên thời gian chờ UI ổn định |
| hằng code | `DeviceClient.timeout` | `20.0` s | Timeout httpx cho mọi request gateway |

## 5. Xử lý lỗi và fallback

| Tình huống | Hành vi (theo code) |
|---|---|
| `target_element_id` không có trong `elements` | `raise ValueError`; upstream planner đã guard, navigator bắt được đưa vào root cause |
| Gateway trả `ok: false` (ví dụ input text khi chưa focus) | Không raise; `_flag_rejections` ghi `device_rejected` vào record, verify sẽ fail với root cause trung thực |
| Gateway unreachable / HTTP error | `DeviceClient` raise `DeviceError`; navigator bắt tại `_run_step`, ghi `root_cause = "device gateway error: ..."`, bước fail sạch |
| `WAIT` thiếu `value` | Mặc định 500 ms |
| `SWIPE` thiếu `swipe_direction` | Mặc định `down` |
| `state()` thiếu width height | Fallback 1280x800 khi tính tọa độ swipe |
| UI có vùng động (clock, cursor) sau action | `wait_settled` không kẹt: tolerance pixel-diff cho qua, xấu nhất trả đủ `max_wait_ms = 2000` rồi đi tiếp |
| `VERIFY` / `DONE` | Không gọi thiết bị, record vẫn có dòng `(no device action)` để log liền mạch |

## 6. Kiểm thử và bằng chứng

- `ai-multi-agent/tests/test_vision_core.py` (30 test pass, 26/07/2026) cover
  gián tiếp hợp đồng repeat: `test_set_temperature_computes_repeat_from_current_value`
  (planner tính `repeat == 4` cho 22.0 xuống 20.0 độ, chính chuỗi tap mà
  executor phát) và `test_plan_action_clamps_repeat` (repeat 99 bị pydantic
  từ chối trước khi tới executor). Executor không có unit test riêng vì logic
  là dispatch mỏng quanh I O thiết bị; nó được cover bằng E2E.
- E2E 5 bước tiếng Việt trên simulator (laptop CPU): 5/5 = 100 phần trăm
  completion, ~1.3-1.5 s mỗi bước đã bao gồm execute + wait_settled; verify
  chéo VHAL khớp (AC, nhiệt độ, Bluetooth) chứng tỏ chuỗi tap repeat đưa
  trạng thái xe tới đúng giá trị đích.
- Chaos run đổi theme giữa chừng: 6/6 bước thành công, trong đó 1 bước fail
  verify rồi được tier-4 re-plan cứu, nhánh `executed_retry` dùng lại đúng
  `execute()` này.

## 7. Giới hạn và hướng mở rộng

- `input_text` gửi cả chuỗi một lần qua `/device/text`; chưa hỗ trợ gõ từng
  ký tự, phím đặc biệt (Enter, Backspace) hay IME tiếng Việt trên thiết bị
  thật. Mở rộng: thêm endpoint keyevent vào contract gateway.
- SWIPE luôn xuất phát từ tâm màn hình với span cố định 25 phần trăm; chưa
  swipe trong một element cụ thể (ví dụ cuộn một list con). Mở rộng: khi
  `target_element_id` đi kèm SWIPE thì lấy tâm và biên của bbox element.
- `_REPEAT_GAP_S` là hằng số; UI thật có animation chậm có thể cần gap lớn
  hơn. Có thể chuyển thành per-step param như `settle_ms` nếu đo thấy cần.
- `wait_settled` ngưỡng 12 mức xám / 0.1 phần trăm pixel là giá trị chỉnh tay
  trên simulator; màn hình thật nhiều vùng động (bản đồ, media) có thể cần
  ngưỡng theo vùng hoặc mask vùng động.
- `device_rejected` hiện chỉ được ghi vào record cho verifier và reporter
  đọc; chưa có nhánh heal riêng phản ứng tức thì với rejection (ví dụ tap
  lại field trước khi gửi text). Ứng viên cho tier heal mới nếu gặp trên
  VDP/CarSky.
