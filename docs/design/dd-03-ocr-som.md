# DD-03 — OCR va Set-of-Marks (Detailed Design)

> Một phần của bộ tài liệu thiết kế Vision-Based UI Navigation Agent.
> Kiến trúc tổng thể: [ad.md](ad.md). Danh mục DD: [README.md](README.md).

## 1. Mục đích và phạm vi

Detector (DD-02) trả lời "WHERE is something clickable"; module này trả lời
"WHAT does it say" và "which NUMBER is it". Gồm ba phần trong `vision/`:

- **OCR** (`ocr.py`): gắn nhãn chữ vào từng element đã detect, để lệnh
  "bat AC" map được vào toggle có label "AC".
- **Set-of-Marks** (`som.py`): đánh số element theo reading order ổn định,
  vẽ ảnh SoM có badge số, và sinh `element_table` dạng text cho prompt.
  Đây là cơ chế anti-hallucination theo paper SoM của Microsoft (cùng cơ chế
  OmniParser dùng cho GPT-4V): LLM chỉ chọn MỘT SỐ, không bao giờ sinh tọa
  độ pixel, vì frontier VLM grounding tọa độ rất kém (GPT-4o 0.8% trên
  ScreenSpot-Pro, xem ADR-1).
- **Perception pass** (`perception.py::perceive`): gộp 4 stage
  detect -> oracle labels -> OCR attach -> SoM thành một hàm dùng chung.

Phục vụ trực tiếp cả 3 tiêu chí BTC: (1) element detection accuracy (ảnh SoM
là bằng chứng nộp được), (2) task completion rate (planner cần text + số để
chọn đúng element), (3) self-healing (T2 text match và T3 VLM đều tiêu thụ
text và `element_table`).

KHÔNG làm: không detect element (DD-02), không quyết định action (DD-05),
không train model OCR riêng (dùng PaddleOCR/pytesseract off-the-shelf).

## 2. Vị trí trong kiến trúc

`ui_navigator` gọi `perceive()` tại 3 điểm trong vòng lặp bước: trước khi
plan, sau khi act (cho verify), và sau khi heal (re-verify). Unit demo
`ui_detector` và healer T1 chạy cùng chuỗi 4 stage nhưng inline (xem 3.3).
`planner` và healer T3/T4 tiêu thụ `element_table`.

```mermaid
flowchart LR
    NAV[ui_navigator] --> PER[perceive]
    PER --> DET[detect_elements DD-02]
    PER --> OCR[attach_text]
    PER --> SOM[assign_marks]
    OCR -.->|oracle fallback| GW[device gateway elements]
    PLN[planner DD-05] --> TBL[element_table]
    H3[healer T2 T3] --> TBL
    RPT[navigator artifacts] --> DRW[draw_som]
```

## 3. Thiết kế chi tiết

### 3.1 Cấu trúc code

| File | Hàm chính | Trách nhiệm |
|---|---|---|
| `vision/ocr.py` | `attach_text(image, elements, mode, oracle_elements)` | Ladder backend, điền `element["text"]` in place, trả `(elements, meta{backend, latency_ms})` |
| `vision/ocr.py` | `_run_paddle(image)` | PaddleOCR full-image, singleton lazy-init sau `threading.Lock`, quad -> bbox `[x,y,w,h]` |
| `vision/ocr.py` | `_run_tesseract(image)` | `pytesseract.image_to_data`, lọc text rỗng và conf < 40, chuẩn hóa conf về 0..1 |
| `vision/ocr.py` | `_from_oracle(elements, oracle_elements)` | Copy label từ element tree của device theo `max(IoU, containment)`, stamp `text_source="oracle"` |
| `vision/ocr.py` | `_assign_words(elements, words)` | Gán mỗi word OCR cho element NHỎ NHẤT chứa tâm word; fallback nearest trong 60px |
| `vision/ocr.py` | `_containment(det, oracle)` | Tỷ lệ diện tích box detect nằm trong box oracle, guard container > 12x |
| `vision/som.py` | `assign_marks(elements)` | Sắp reading order (hàng 40px trên xuống, trái sang phải), gán `element_id` = index |
| `vision/som.py` | `draw_som(image, elements)` | Bản copy có khung màu + badge số (đỏ interactable, cam display-only) |
| `vision/som.py` | `element_table(elements, max_items=80)` | Một dòng text mỗi element cho prompt planner |
| `vision/perception.py` | `perceive(device, image, detector_mode, ocr_mode)` | Gộp 4 stage, trả `(elements, det_meta, ocr_meta)` |
| `vision/perception.py` | `oracle_labels(device, backend, ocr_mode)` | Lấy ground-truth labels từ gateway chỉ khi OCR có thể cần fallback |

### 3.2 Luồng xử lý

```mermaid
sequenceDiagram
    autonumber
    participant C as Caller navigator
    participant P as perceive
    participant D as detect_elements
    participant G as Device gateway
    participant O as attach_text
    participant S as assign_marks
    C->>P: image, detector_mode, ocr_mode
    P->>D: detect
    D-->>P: elements + det_meta
    P->>G: GET elements khi can fallback
    G-->>P: oracle_els hoac None
    P->>O: elements, mode, oracle_els
    Note over O: ladder paddle roi tesseract roi oracle
    O-->>P: elements co text + ocr_meta
    P->>S: danh so reading order
    S-->>C: elements + det_meta + ocr_meta
```

Từng bước:

1. `detect_elements` (DD-02) trả element có bbox/type/confidence nhưng chưa
   có `element_id` và `text`.
2. `oracle_labels` chỉ gọi `device.elements()` khi: có device, detector
   backend KHÔNG phải `oracle` (đã có label sẵn thì khỏi lấy lại), và
   `ocr_mode != "off"`. `DeviceError` trả `None` thay vì raise.
3. `attach_text` resolve mode theo thứ tự: tham số per-step -> env
   `VISION_OCR` -> `"auto"`. Với `auto`, ladder là
   `["paddle", "tesseract", "oracle"]`; backend nào raise thì log info và
   trượt xuống backend kế. Backend chạy thật được ghi vào
   `meta["backend"]` và per-element `text_source` (giữ perception "trung
   thực quan sát được" theo yêu cầu phi chức năng của AD).
4. Với paddle/tesseract: `_assign_words` duyệt words theo thứ tự `(y, x)`
   (để text ghép vào element đúng thứ tự đọc), tính tâm word, chọn element
   nhỏ nhất chứa tâm; word rơi ngoài mọi element thì gán cho element gần
   nhất trong 60px (label thường nằm sát ngoài box của toggle). Text nối
   chuỗi bằng space, `text_source="ocr"`.
5. Với oracle: `_from_oracle` chỉ điền element chưa có text, match bằng
   `max(IoU, containment)` ngưỡng 0.25, kèm copy `state` và `id -> key`.
6. `assign_marks` sort theo `(bbox_y // 40, bbox_x)` rồi gán
   `element_id = 0..n-1`. Cùng một màn hình luôn cho cùng numbering.

### 3.3 Quyết định thiết kế đáng chú ý

- **Ladder paddle -> tesseract -> oracle, không hard-require**: PaddleOCR
  chính xác nhất trên UI text nhưng install nặng; tesseract nhẹ nhưng yếu
  với chữ nhỏ/stylized; oracle KHÔNG phải vision, chỉ là dev fallback và bị
  đóng dấu `text_source="oracle"` để không "giả vờ vision". Mọi backend fail
  thì run vẫn tiếp tục với `backend="none"` (planner còn type + vị trí).
- **Match oracle bằng `max(IoU, containment)` chứ không IoU thuần**: box
  text detect được ôm sát glyph, còn box oracle từ element tree có padding,
  nên IoU thuần under-match (docstring `_from_oracle` ghi rõ). Containment =
  phần diện tích box detect nằm trong box oracle; box detect nằm gọn trong
  box oracle thì là cùng một element dù IoU thấp. Test
  `test_from_oracle_uses_containment_not_just_iou` chốt hành vi này bằng số
  liệu box thật (det 84x35 trong oracle 170x96).
- **Guard container 12x + tie-break box oracle nhỏ nhất**: containment thuần
  sẽ để card to nuốt mọi blob nhỏ, nên `_containment` trả 0 khi diện tích
  oracle > 12x diện tích detect, và khi hòa điểm thì `_from_oracle` chọn box
  oracle NHỎ NHẤT (comment trong code: text blob trong card phải lấy text
  của label, không phải của card).
- **Gán word cho element nhỏ nhất chứa tâm**: nested layout (label nằm trong
  button nằm trong card) rất phổ biến trên HMI; nếu gán cho element đầu tiên
  chứa tâm thì card ngoài cùng hút hết chữ. Test
  `test_assign_words_prefers_smallest_containing_element` chốt: card 400x200
  không nhận chữ, label 100x40 bên trong nhận.
- **SoM numbering theo reading order với row bucket 40px**: sort thuần theo
  `y` sẽ đảo số giữa các element cùng hàng lệch nhau vài pixel;
  `bbox_y // 40` gom về hàng rồi mới xét `x`, nên numbering ổn định giữa các
  frame, quan trọng cho few-shot prompt và cho người đọc log.
- **`perceive()` để pipeline sống một chỗ**: cùng chuỗi 4 stage cần trước
  planning, sau acting (verify), sau heal (re-verify) trong
  `vision/navigator.py` (3 call sites). Lưu ý trung thực: unit `ui_detector`
  và healer T1 hiện vẫn chạy chuỗi này inline vì cần chen giữa pipeline
  (ui_detector cần `det_meta` per-config, T1 đổi backend + upscale ảnh),
  xem mục 7.

## 4. Interface

### 4.1 Input / Output

Chữ ký thật trong code:

```python
# vision/ocr.py
def attach_text(image: Image.Image, elements: list[dict[str, Any]],
                mode: str = "", oracle_elements: list[dict[str, Any]] | None = None,
                ) -> tuple[list[dict[str, Any]], dict[str, Any]]
# meta = {"backend": "paddle|tesseract|oracle|off|none", "latency_ms": float}

# vision/som.py
def assign_marks(elements: list[dict[str, Any]]) -> list[dict[str, Any]]
def draw_som(image: Image.Image, elements: list[dict[str, Any]]) -> Image.Image
def element_table(elements: list[dict[str, Any]], max_items: int = 80) -> str

# vision/perception.py
def perceive(device: DeviceClient | None, image: Image.Image,
             detector_mode: str, ocr_mode: str,
             ) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]
```

Element sau `perceive` (schema `vision/types.py::element()`): có thêm
`element_id` (số SoM), `text`, `text_source` ("ocr" | "oracle" | "none"),
có thể thêm `state`/`key` khi oracle match. Dòng `element_table` mẫu
(docstring): `[7] toggle "AC" state=off center=(595,456)`; element không
interactable có hậu tố `(display-only)`; quá `max_items` thì chèn dòng
`... and N more`.

### 4.2 Cấu hình

| Nguồn | Key | Giá trị | Ý nghĩa |
|---|---|---|---|
| env | `VISION_OCR` | `auto`/`paddle`/`tesseract`/`oracle`/`off` | Mặc định toàn hệ thống, `auto` = ladder |
| per-step (builder) | `ocr` | như trên | Đè env cho từng step, khai trong SPEC của `ui_detector` và navigator |
| per-step (builder) | `detector` | `auto`/`rtdetr`/`heuristic`/`oracle` | Ảnh hưởng gián tiếp: detector `oracle` thì bỏ qua fetch oracle labels |
| hằng trong code | tesseract conf cutoff 40, oracle score 0.25, nearest 60px, container guard 12x, row bucket 40px, `max_items` 80 | | Ngưỡng hành vi, chưa expose ra config |

## 5. Xử lý lỗi và fallback

| Tình huống | Hành vi (theo code) |
|---|---|
| PaddleOCR chưa cài / crash | `attach_text` bắt Exception, log info, trượt xuống tesseract |
| pytesseract chưa cài / crash | trượt xuống oracle |
| Mọi backend fail | trả `backend="none"`, text để trống, KHÔNG raise, run tiếp tục |
| `mode="off"` | trả ngay `backend="off"`, latency 0, phục vụ pure-detection experiment |
| Backend lạ trong mode | raise `ValueError` bên trong vòng ladder, bị bắt và coi như backend fail |
| Device `None` / detector đã là oracle / ocr off | `oracle_labels` trả `None`, `_from_oracle` chạy với list rỗng (không match gì) |
| `device.elements()` raise `DeviceError` | `oracle_labels` trả `None` |
| Word OCR không nằm trong element nào | gán cho element gần nhất trong 60px, xa hơn thì bỏ word |
| Box oracle to hơn 12x box detect | `_containment` trả 0.0 (chống card nuốt blob) |
| Oracle match dưới ngưỡng 0.25 hoặc oracle không có text | element giữ text rỗng |
| Font TTF không có (không phải Windows/thiếu DejaVu) | `_font` rơi về `ImageFont.load_default`, thêm nhánh `TypeError` cho Pillow cũ |
| `textbbox` fail | ước lượng badge `14*len(label) x 18` để vẫn vẽ được |

## 6. Kiểm thử và bằng chứng

Test trong `ai-multi-agent/tests/test_vision_core.py` (thuộc bộ 30 unit
tests pass, đo 26/07/2026):

| Test | Chốt hành vi |
|---|---|
| `test_assign_words_prefers_smallest_containing_element` | word vào element nhỏ nhất chứa tâm, card ngoài không hút chữ |
| `test_from_oracle_uses_containment_not_just_iou` | box glyph-hugging vẫn match oracle box có padding, `text_source="oracle"` |
| `test_assign_marks_reading_order_is_stable` | 3 element 2 hàng ra đúng thứ tự A, B, C với id 0, 1, 2 |
| `test_element_table_lines` | dòng chứa `"AC" state=off` và `[0]` |
| (gián tiếp) các test verifier / healer T2 | dùng `assign_marks` + `element_table` làm fixture, chứng minh downstream tiêu thụ đúng schema |

Bằng chứng runtime: E2E 5 bước tiếng Việt 5/5 = 100% completion ở
~1.3-1.5s/bước trên laptop CPU đã bao gồm OCR attach trong mỗi
`perceive()`; ảnh SoM mỗi bước (`step_NN_som.png`) là Visual State Capture
nộp BTC; chaos run 6/6 có T2/T3 hoạt động trên text do module này gắn.

## 7. Giới hạn và hướng mở rộng

- **PaddleOCR khởi tạo `lang="en"`, tắt angle cls**: đủ cho UI simulator
  (label tiếng Anh) nhưng chữ tiếng Việt có dấu trên HMI thật sẽ kém; bước
  tiếp theo là expose lang qua config và bật multilingual model.
- **Row bucket 40px là hằng cứng**: element nằm sát biên bucket (y = 39 vs
  41) có thể đổi hàng giữa hai frame gần giống nhau; đủ ổn cho demo nhưng
  hướng mở là gom hàng theo overlap dọc thay vì chia lưới cố định.
- **`perceive()` chưa phủ đủ mọi call site**: `node/vision/ui_detector.py`
  và healer T1 vẫn inline 4 stage (lý do kỹ thuật ở 3.3); refactor để
  `perceive()` nhận backend override + trả đủ meta sẽ xóa nốt trùng lặp.
- **OCR full-image mỗi frame, không cache**: paddle chiếm phần lớn latency
  OCR; hướng mở là crop theo bbox element hoặc skip OCR khi pixel diff nhỏ.
- **Ngưỡng (0.25, 60px, 12x, conf 40) chưa expose config**: tune bằng
  cách sửa code; nên chuyển vào `shared/config.py` khi chạy trên UI VDP
  thật có mật độ element khác simulator.
- **`element_table` cắt ở 80 element**: màn hình dày đặc hơn sẽ mất thông
  tin cuối bảng; cần ưu tiên interactable trước khi cắt.
