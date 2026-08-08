# DD-08 — Self-Healing 4 tầng (Detailed Design)

> Một phần của bộ tài liệu thiết kế Vision-Based UI Navigation Agent.
> Kiến trúc tổng thể: [ad.md](ad.md). Danh mục DD: [README.md](README.md).

## 1. Mục đích và phạm vi

Self-Healing là câu trả lời cho câu hỏi "bước này không đi đúng kế hoạch thì
sao". Module `vision/healer.py` cung cấp 4 tầng phục hồi leo thang, tầng rẻ
chạy trước tầng đắt, mỗi lần thử (thành công hay thất bại) đều sinh một
`heal_event` để report chỉ ra được ĐÚNG CHỖ run đã thích ứng.

- **Phục vụ tiêu chí BTC**: tiêu chí 3 (adaptability / self-healing) sống
  trọn ở đây. `heal_events` trong execution log là bằng chứng chấm được,
  không phải lời kể; metrics `heal_attempts` và `steps_saved_by_healing`
  xuất hiện trong summary report (DD-10).
- **Hai loại thất bại được xử lý**: (a) grounding fail, planner ném
  `TargetNotFound` vì không thấy element mục tiêu (T1 đến T3); (b) verify
  fail, action đã chạy nhưng verifier báo trạng thái không đổi đúng (T4).
- **KHÔNG làm**: healer không tự chụp lại vòng lặp, không tự execute, không
  tự verify. Navigator (DD-09) là bên sequence các tầng và chạy lại action;
  mỗi tier chỉ trả về `(PlanAction | None, heal_event)`. Healer cũng không
  retry mạng hay xử lý lỗi gateway (đó là việc của DeviceClient, DD-01).

## 2. Vị trí trong kiến trúc

Navigator gọi healer ở hai điểm trong `_run_step`: khi planner ném
`TargetNotFound` (hàm `_heal_grounding` chạy T1 -> T2 -> T3) và khi verify
fail (gọi thẳng `tier4_replan` một lần). Healer tái dùng các module perception
và reasoning sẵn có thay vì tự cài lại.

```mermaid
flowchart LR
    NAV[navigator _run_step] -->|TargetNotFound| HG[_heal_grounding T1 T2 T3]
    NAV -->|verify fail| T4[tier4_replan]
    HG --> H[vision healer]
    T4 --> H
    H --> DET[detect_elements]
    H --> OCR[attach_text]
    H --> SOM[assign_marks va element_table]
    H --> PLN[plan_rules norm has_word]
    H --> LLM[llm complete key pool]
    H --> DEV[DeviceClient oracle elements]
```

## 3. Thiết kế chi tiết

### 3.1 Cấu trúc code

| File | Hàm chính | Trách nhiệm |
|---|---|---|
| `vision/healer.py` | `tier1_redetect(device, image, primary_backend, ocr_mode, instruction)` | Perception retry: detect lại bằng backend thay thế, rồi backend gốc với ảnh upscale 1.5x; OCR + SoM + `plan_rules` trên kết quả mới |
| `vision/healer.py` | `tier2_text_match(instruction, elements)` | Grounding retry: bỏ qua type priors, chọn element có OCR text trùng token với instruction (word-boundary) |
| `vision/healer.py` | `tier3_vlm(instruction, som_image_b64, elements)` | Perception-by-LLM: gửi ảnh SoM cho multimodal model, model trả về số mark cần tap |
| `vision/healer.py` | `tier4_replan(instruction, elements, history, failure, exclude_element_id)` | Reasoning retry: LLM re-plan với failure context; offline fallback là rules nới lỏng, loại trừ element vừa fail |
| `vision/healer.py` | `_upscale`, `_rescale`, `_safe_oracle` | Helpers: phóng ảnh 1.5x, quy đổi bbox về native pixels, lấy oracle elements không ném exception |
| `vision/navigator.py` | `_heal_grounding` | Sequence T1 -> T2 -> T3, append từng `heal_event` vào step record |
| `vision/navigator.py` | `_run_step` (nhánh verify fail) | Gọi T4 đúng một lần, carry `expected_state` gốc, execute + verify lại |
| `vision/types.py` | `heal_event(tier, name, detail, success)` | Dict chuẩn `{tier, name, detail, success}` ghi vào `step.heals[]` |

### 3.2 Luồng xử lý

```mermaid
flowchart TD
    A[Planner nem TargetNotFound] --> T1[T1 re-detect: backend thay the roi backend goc voi anh 1.5x]
    T1 -->|co action| RUN[Navigator execute action]
    T1 -->|fail| T2[T2 text match: OCR label trung token instruction]
    T2 -->|co action| RUN
    T2 -->|fail| T3[T3 VLM: nhin anh SoM chon so mark]
    T3 -->|co action| RUN
    T3 -->|fail| STOP[Step failed voi root_cause]
    V[Verify fail sau khi execute] --> T4[T4 re-plan: LLM voi failure context hoac rules loai tru element vua fail]
    T4 -->|co action| RETRY[Execute retry roi verify voi expected_state goc]
    T4 -->|fail| STOP
```

Chi tiết từng tầng theo code thật:

1. **T1 re-detect** chạy 2 pass: pass 1 dùng backend thay thế theo map
   `{rtdetr -> heuristic, heuristic -> oracle, oracle -> heuristic}` trên ảnh
   gốc; pass 2 dùng backend gốc trên ảnh phóng 1.5x (ý tưởng "any resolution"
   của Ferret-UI ở dạng rẻ, cứu icon nhỏ). Pass nào ra elements thì gắn OCR
   (`attach_text`), đánh mark (`assign_marks`) rồi `plan_rules` luôn; action
   trả về mang `planner = "heal_t1"`. Exception trong một pass (kể cả
   `TargetNotFound` từ `plan_rules`) chỉ được ghi vào chuỗi `tried`, không
   ném ra ngoài.
2. **T2 text match** normalize instruction (`norm`), tách token dài hơn 1 ký
   tự, cộng điểm 1 cho mỗi token khớp word-boundary (`has_word`) và cộng 2
   cho mỗi concept (`concepts_in`, dùng chung với planner) khớp nguyên cụm
   hoặc từ đầu cụm. Element điểm cao nhất thắng, action CLICK với
   `confidence = 0.5`. Không có type priors, không threshold nào ngoài
   "chia sẻ token có nghĩa".
3. **T3 VLM** yêu cầu có LLM key (`llm.available()`) và có ảnh SoM base64.
   Prompt hệ thống mô tả badge đỏ đánh số, model trả JSON
   `{"element_id": n, "reason": "..."}`; id lạ bị reject bằng ValueError.
   Action CLICK với `confidence = 0.6`, `planner = "heal_t3"`.
4. **T4 re-plan** nhận `failure` (ghép từ các check verify fail), 5 action
   gần nhất trong history và bảng elements của màn hình SAU action. Nhánh
   LLM validate `target_element_id` phải tồn tại; nhánh offline chọn element
   interactable có text và confidence cao nhất, LOẠI TRỪ
   `exclude_element_id` (element vừa fail verify) để không click lại đúng
   chỗ cũ, `confidence = 0.35`.
5. **Carry expected_state gốc**: trong `_run_step`, nếu action T4 không có
   `expected_state` thì navigator gán lại `expected_state` của action gốc
   trước khi verify lại. Comment trong code nói rõ lý do: retry phải thỏa
   MỤC TIÊU GỐC, nếu không một cú click last-resort chỉ đổi pixel cũng "pass".

### 3.3 Quyết định thiết kế đáng chú ý

- **Rẻ trước đắt sau**: T1 và T2 thuần local (detector + string match,
  không mạng), T3 và T4 mới gọi LLM. Thứ tự này giữ latency thấp cho đa số
  ca hỏng và giữ demo sống khi không có key (T3/T4-LLM tự degrade).
- **Bug thật đã sửa ở T1**: oracle bỏ qua ảnh đầu vào và trả bbox theo
  NATIVE pixels; phiên bản đầu upscale ảnh rồi rescale mọi bbox về 1/1.5,
  vô tình chia tọa độ tap thật của oracle. Fix trong code: không bao giờ
  upscale cho oracle (`image if primary_backend == "oracle"`), và chỉ
  `_rescale` khi `img is not image and meta["backend"] != "oracle"` (backend
  thực chạy có thể khác backend yêu cầu do thang degrade của DD-02).
- **T2 dùng word-boundary thay vì substring**: `has_word` và `concepts_in`
  dùng chung với planner (DD-05), tránh kiểu "AC" match vào "acoustic";
  concept nguyên cụm được cộng điểm gấp đôi token lẻ để ưu tiên khớp ngữ
  nghĩa thay vì trùng chữ tình cờ.
- **Pure-VLM grounding chỉ là last resort có chủ đích** (ADR-1): GPT-4o chỉ
  đạt 0.8% trên ScreenSpot-Pro nên T3 không sinh tọa độ mà chỉ chọn SỐ mark
  trên ảnh SoM, và chỉ chạy khi hai tầng rẻ hơn đã thua.
- **Mỗi tier không được raise**: mọi exception đều được nuốt và chuyển thành
  `heal_event(success=False)` với tên exception trong `detail`; navigator
  nhờ đó sequence tuyến tính không cần try/except riêng cho từng tier.
- **heal_event ghi cả thất bại**: sự kiện fail cũng có giá trị chấm điểm,
  nó chứng minh hệ thống ĐÃ thử thích ứng và report chỉ ra được vì sao tầng
  đó không cứu được (ví dụ "no label overlaps target").

## 4. Interface

### 4.1 Input / Output

Chữ ký thật trong `vision/healer.py`:

```python
def tier1_redetect(device: DeviceClient, image: Image.Image,
                   primary_backend: str, ocr_mode: str, instruction: str,
                   ) -> tuple[PlanAction | None, list[dict] | None, dict]
    # (action, elements_used, heal_event) - elements_used thay bo elements cu

def tier2_text_match(instruction: str, elements: list[dict],
                     ) -> tuple[PlanAction | None, dict]

def tier3_vlm(instruction: str, som_image_b64: str | None,
              elements: list[dict]) -> tuple[PlanAction | None, dict]

def tier4_replan(instruction: str, elements: list[dict], history: list[str],
                 failure: str, exclude_element_id: int | None = None,
                 ) -> tuple[PlanAction | None, dict]
```

Schema `heal_event` (ghi vào `step.heals[]` của execution log):

```json
{"tier": 1, "name": "re-detect",
 "detail": "backend=heuristic scale=1x -> 12 elements, planned CLICK",
 "success": true}
```

`name` theo tier: `re-detect`, `ocr-text-match`, `vlm-fallback`, `re-plan`.
`PlanAction` trả về mang `planner` = `heal_t1` .. `heal_t4` để log và report
phân biệt được action gốc với action phục hồi.

### 4.2 Cấu hình

| Loại | Khóa | Ảnh hưởng tới healer |
|---|---|---|
| Per-step (navigator conf) | `self_healing` (default true) | Tắt là bỏ toàn bộ T1-T4; step fail ngay với root_cause |
| Per-step | `detector` | Quyết định `primary_backend` truyền vào T1, tức là cả backend thay thế |
| Per-step | `ocr` | Mode OCR dùng khi T1 gắn text cho elements mới detect |
| Env | LLM key pool (qua `vision/llm.py`) | Không key: T3 fail ngay, T4 rơi xuống nhánh rules offline |
| Hằng trong code | `_upscale factor = 1.5` | Hệ số phóng ảnh pass 2 của T1 |
| Hằng trong code | `max_tokens` 300 (T3), 500 (T4) | Giới hạn reply LLM |

## 5. Xử lý lỗi và fallback

| Tình huống | Hành vi (theo code) |
|---|---|
| T1: một pass detect ném exception (kể cả `TargetNotFound`) | Ghi `backend: ExceptionName` vào `tried`, thử pass kế tiếp |
| T1: pass trả 0 elements | Ghi `backend: 0 elements`, thử pass kế tiếp |
| T1: cả 2 pass thất bại | Trả `(None, None, heal_event(success=False, detail=tried))` |
| T1: primary backend là oracle | Pass 2 dùng ảnh gốc, không upscale (bbox oracle là native pixels) |
| T1: `device.elements()` lỗi khi lấy oracle text | `_safe_oracle` trả `[]`, OCR vẫn chạy tiếp |
| T2: không element nào có text trùng token | `(None, heal_event("no label overlaps target", False))` |
| T3: thiếu LLM key hoặc thiếu ảnh SoM | Fail ngay không gọi mạng: `"no LLM keys or no SoM image"` |
| T3: model trả id không tồn tại hoặc JSON hỏng | Exception bị bắt, heal_event fail với message lỗi |
| T4: LLM lỗi hoặc trả action có element id sai | `log.info` rồi rơi xuống nhánh rules offline |
| T4 offline: không còn candidate (đã loại element fail, element không text) | `(None, heal_event("no untried candidates", False))` |
| Navigator: `self_healing=false` khi `TargetNotFound` | Không heal, root_cause `element not found`, step failed |
| Navigator: T1-T3 đều trả None | root_cause `element not found after healing`, step failed |
| Navigator: T4 trả action nhưng verify retry vẫn fail | Step failed, root_cause lấy từ verify; không retry lần 2 |

## 6. Kiểm thử và bằng chứng

Unit tests trong `ai-multi-agent/tests/test_vision_core.py` (thuộc bộ 30
tests pass, đo 26/07/2026):

- `test_tier2_text_match_ignores_type_priors`: element type `text` mang chữ
  "Bluetooth" vẫn được T2 chọn CLICK cho lệnh "bat bluetooth len", chứng
  minh T2 bỏ qua type priors đúng thiết kế.
- `test_tier2_text_match_reports_failure`: lệnh "bat massage" trên màn
  climate trả `action is None` và `heal_event.success == False`.
- `test_metrics_completion_rate_and_healing`: metrics đếm đúng
  `heal_attempts = 3` và `steps_saved_by_healing = 1` (bước success có heal).

Bằng chứng E2E (simulator, laptop CPU, 26/07/2026): chaos run đổi theme giữa
chừng đạt 6/6 bước, trong đó 1 bước verify fail được T4 re-plan cứu thành
success; run thường 5 bước tiếng Việt đạt 5/5 không cần heal, ~1.3-1.5s/bước.
Chuỗi `heal_events` của chaos run nằm trong `execution_log.json` và được
report.html hiển thị, dùng trực tiếp làm bằng chứng tiêu chí 3.

## 7. Giới hạn và hướng mở rộng

- T4 chỉ chạy đúng MỘT lần cho mỗi verify fail và T1-T3 mỗi tier một lượt;
  chưa có vòng lặp heal đa lượt với budget. Đây là chủ đích chống loop vô
  hạn trong demo, nhưng UI thật phức tạp có thể cần 2-3 lượt T4 với budget
  thời gian.
- T2 phụ thuộc chất lượng OCR: element không có text (icon thuần) là vô hình
  với T2, dồn gánh nặng sang T3 vốn cần LLM key.
- Nhánh offline của T4 khá thô (click element confidence cao nhất chưa thử);
  đủ để demo không chết khi mất mạng nhưng không thay được LLM re-plan.
- Alternate map của T1 cố định trong code; khi có thêm backend detector mới
  (DD-02) phải nhớ cập nhật map thủ công.
- Hướng mở: cho phép T4 đề xuất chuỗi 2 action (navigate rồi click), thêm
  memory giữa các step để không lặp lại heal đã fail trên cùng màn hình, và
  đo riêng heal-success-rate theo tier trên bộ chaos scenario lớn hơn.
