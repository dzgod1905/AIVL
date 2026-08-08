# DD-02 — Element Detection (Detailed Design)

> Một phần của bộ tài liệu thiết kế Vision-Based UI Navigation Agent.
> Kiến trúc tổng thể: [ad.md](ad.md). Danh mục DD: [README.md](README.md).

## 1. Mục đích và phạm vi

Detection là tầng perception: nhận một screenshot (PIL Image) và trả về danh
sách element có `bbox`, `type`, `confidence`, `source`. Đây là thành phần phục
vụ trực tiếp tiêu chí chấm số 1 (element detection accuracy), đồng thời là nền
cho tiêu chí 2 và 3: planner chỉ chọn được đúng element nếu detection tìm ra
nó, và tầng self-healing T1 (re-detect, xem DD-08) hoạt động bằng cách đổi
backend detection.

Thiết kế theo ADR-2 của [ad.md](ad.md): một thang (ladder) 3 backend hoán đổi
được, chọn qua env hoặc per-step config, chế độ `auto` tự trượt xuống và luôn
ghi rõ backend nào thực sự chạy.

Phạm vi KHÔNG bao gồm:

- Gắn text cho element và đánh số Set-of-Marks (DD-03, chạy sau detection).
- Train và eval model RT-DETR (DD-12, gồm autolabel và train_rtdetr).
- Giao tiếp thiết bị: backend `oracle` chỉ gọi qua `DeviceClient` (DD-01).

## 2. Vị trí trong kiến trúc

`ui_navigator` gọi `detect_elements` ở đầu mỗi bước instruction (ảnh BEFORE).
Tầng self-healing T1 gọi lại nó với backend khác khi grounding thất bại
(ADR-5). Kết quả đi tiếp vào `ocr.attach_text` rồi `som.assign_marks`.

```mermaid
flowchart LR
    NAV[ui_navigator moi buoc] --> DE[detect_elements]
    HEAL[self-healing T1 re-detect] --> DE
    DE --> RT[backend rtdetr]
    DE --> HE[backend heuristic]
    DE --> OR[backend oracle]
    OR --> GW[device gateway]
    DE --> NEXT[ocr va som DD-03]
```

## 3. Thiết kế chi tiết

### 3.1 Cấu trúc code

| File | Hàm / lớp chính | Trách nhiệm |
|---|---|---|
| `vision/detect/__init__.py` | `detect_elements(image, device, mode)` | Thang backend: xác định thứ tự, auto fall-through (exception và kết quả rỗng), trả `(elements, meta)` với meta ghi backend/latency/note |
| `vision/detect/rtdetr.py` | `_load()`, `detect(image)` | Lazy singleton load checkpoint HuggingFace (AutoImageProcessor + AutoModelForObjectDetection), inference no_grad, post-process theo `RTDETR_THRESHOLD`, map id2label sang type |
| `vision/detect/heuristic.py` | `detect(image)`, `_dedup(boxes)`, `_contains(outer, inner)`, `_guess_type(...)` | Classical CV 3-cue fusion + navbar band pass, dedup IoU/containment, phân loại type theo geometry |
| `vision/detect/oracle.py` | `detect(device)` | Đọc element tree từ gateway qua `DeviceClient.elements()`, stamp `source="oracle"` |
| `vision/types.py` | `element(...)`, `iou(a, b)` | Schema element JSON-serializable thống nhất; IoU dùng chung cho dedup và eval |

Hằng số geometry của heuristic nằm ngay đầu file: `MIN_W=30`, `MIN_H=20`
(pixel ở bề rộng 1280, scale theo bề rộng thật), `MAX_W_FRAC=0.75`,
`MAX_H_FRAC=0.45`.

### 3.2 Luồng xử lý

```mermaid
flowchart TD
    A[Nhan screenshot va mode] --> B[mode auto thi thu tu la rtdetr heuristic oracle]
    B --> C[Goi backend hien tai]
    C -->|exception| D[Ghi note vao notes va log]
    C -->|auto va ket qua rong chua phai bac cuoi| D
    D --> E{Con backend tiep theo}
    E -->|co| C
    E -->|het| F[Tra ve danh sach rong voi backend none va note]
    C -->|thanh cong| G[Tra ve els va meta gom backend latency note]
```

Từng bước:

1. `mode` lấy theo ưu tiên: tham số per-step > env `VISION_DETECTOR` >
   `"auto"`. Auto đặt thứ tự `["rtdetr", "heuristic", "oracle"]`; mode cụ thể
   thì thang chỉ có đúng một bậc.
2. Mỗi bậc được bấm giờ riêng (`time.perf_counter`), latency của bậc thắng
   ghi vào `meta.latency_ms`.
3. Exception ở bất kỳ bậc nào được bắt, ghi
   `"{backend} unavailable (ExcClass: msg)"` vào notes rồi thử bậc kế.
4. Riêng chế độ auto: kết quả RỖNG cũng fall-through nếu chưa phải bậc cuối,
   với note `"{backend}: 0 elements"`. Lý do (comment trong code): một
   detector không thấy gì trên màn hình có nội dung không được phép thắng
   thang một cách im lặng. Bậc cuối được phép trả rỗng vì hết đường lùi.
5. `meta.note` gộp toàn bộ lịch sử trượt thang, nên execution log luôn cho
   giám khảo thấy perception thực sự chạy bằng gì (yêu cầu "trung thực quan
   sát được" trong AD mục 1.3).

Bên trong `heuristic.detect` (3 cue bổ trợ nhau vì không cue nào phủ cả day
lẫn night theme):

1. Cue 1 Canny edges (40, 130) + dilate + morphological close: bắt widget có
   viền nhưng fill gần màu nền (card, button, input field ở day theme).
2. Cue 2 saturation threshold (kênh S của HSV, ngưỡng 60) + connected
   components, giữ blob có fill ratio >= 0.3: bắt fill màu accent (toggle
   đang bật, tab active) mà edge under-segment.
3. Cue 3 adaptive threshold CẢ HAI polarity (BINARY và BINARY_INV, block 31,
   C 8) + close, fill ratio >= 0.15: bắt khối text và glyph tương phản cao
   (night theme).
4. Extra pass navbar band: vùng y > 0.86 chiều cao ảnh được re-segment bằng
   Canny + kernel nhỏ (9x5), bề rộng box giới hạn <= 0.3 bề rộng ảnh.
5. `_dedup`: sort box theo diện tích giảm dần, drop box có IoU > 0.55 với box
   đã giữ, hoặc box lồng hoàn toàn trong box đã giữ mà box ngoài không lớn
   hơn quá 4 lần.
6. `_guess_type`: phân lớp thô theo geometry và vị trí (y > 0.86 là `tab`,
   aspect 1.7..3.2 và thấp là `toggle`, aspect > 4.5 là `list_item` hoặc
   `text`, còn lại `button`). Confidence = 0.55 + bonus theo diện tích, trần
   0.85.

Câu chuyện số liệu: bản đầu chỉ dùng threshold đạt 47% recall trên bộ ảnh
simulator. Fusion 3 cue + navbar pass nâng recall lên ~74% (IoU 0.3, ground
truth từ oracle có padding nên IoU với box ôm sát glyph vốn thấp), tương ứng
96% theo click-recall (tâm box detect rơi vào box ground truth; tái lập bằng
`python -m vision.tools.tune_heuristic`), đo ngày
26/07/2026.

### 3.3 Quyết định thiết kế đáng chú ý

- **Auto fall-through cả với kết quả rỗng, không chỉ exception.** Trade-off:
  một màn hình thật sự trống sẽ tốn thêm 1-2 lần detect; đổi lại không bao
  giờ có chuyện detector hỏng "thắng" thang và làm planner mù. Bậc cuối được
  miễn để vòng lặp luôn kết thúc.
- **RT-DETR mặc định TẮT khi chưa có checkpoint.** `RTDETR_MODEL` rỗng làm
  `_load()` raise RuntimeError ngay, thang trượt xuống heuristic. Lý do trong
  docstring: checkpoint COCO pretrained không biết gì về UI widget, dùng nó
  im lặng sẽ sinh box rác và che giấu trạng thái thật của model. Thà lộ ra
  "chưa train" còn hơn giả vờ có model.
- **Lazy singleton load với `threading.Lock`.** Import torch và load weights
  đắt; worker Celery không bao giờ dùng backend này thì không phải trả giá.
  Lock chống double-load khi nhiều thread cùng gọi lần đầu.
- **Navbar band pass là fix cho bug thật.** Kernel close lớn (15x9) làm cả
  hàng tab label dính thành một blob full-width, rồi blob này chết ở filter
  `MAX_W_FRAC` nên navbar biến mất hoàn toàn. Fix: re-segment riêng dải đáy
  với kernel nhỏ để mỗi tab label giữ nguyên là một component (comment ngay
  trên đoạn code).
- **Dedup containment có điều kiện tỉ lệ 4x.** Chỉ drop box lồng trong khi
  box ngoài không quá 4 lần diện tích: giữ được cặp card + toggle bên trong
  (khác cấp semantics), nhưng loại blob text bị lặp bên trong chính button
  của nó (docstring `_dedup`).
- **Minh bạch `source` và `text_source` ở cấp schema.** Mọi element bắt buộc
  khai `source` (`rtdetr | heuristic | oracle`) ngay khi tạo qua
  `types.element()`; oracle stamp thêm `text_source="oracle"` khi mang text.
  Đây là cơ chế để log và report chứng minh perception có phải vision thật
  hay không, khớp ADR-2.

## 4. Interface

### 4.1 Input / Output

Chữ ký thật trong code:

```python
def detect_elements(
    image: Image.Image,
    device: DeviceClient | None,
    mode: str = "",
) -> tuple[list[dict[str, Any]], dict[str, Any]]
```

Mỗi element là dict do `vision/types.py::element()` build:

```json
{
  "element_id": 0,
  "type": "toggle",
  "text": "",
  "bbox": [520, 420, 150, 72],
  "center": [595, 456],
  "confidence": 0.612,
  "interactable": true,
  "state": null,
  "key": null,
  "source": "heuristic",
  "text_source": "none"
}
```

Ở tầng detection `text` luôn rỗng và `element_id` chỉ là index tạm (trừ
oracle có sẵn text/key/state); `ocr.attach_text` và `som.assign_marks` chạy
sau mới chốt text và mark id. Meta trả kèm:

```json
{"backend": "heuristic", "latency_ms": 41.7, "note": "rtdetr unavailable (RuntimeError: RTDETR_MODEL is not set (train a checkpoint first))"}
```

### 4.2 Cấu hình

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `VISION_DETECTOR` | `auto` | Backend mặc định: `auto`, `rtdetr`, `heuristic`, `oracle` |
| `RTDETR_MODEL` | rỗng | Đường dẫn checkpoint fine-tuned; rỗng nghĩa là backend rtdetr tắt |
| `RTDETR_THRESHOLD` | `0.35` | Ngưỡng score post-process của RT-DETR |
| Per-step `mode` | rỗng | Tham số `mode` của `detect_elements`, do builder per-step config truyền vào, đè lên env |

Các ngưỡng heuristic (`MIN_W`, `MIN_H`, `MAX_W_FRAC`, `MAX_H_FRAC`, ngưỡng
Canny/saturation/adaptive, IoU dedup 0.55) là hằng trong code, không expose
qua env.

## 5. Xử lý lỗi và fallback

| Tình huống | Hành vi (theo code) |
|---|---|
| `RTDETR_MODEL` rỗng | `_load()` raise RuntimeError; auto trượt sang heuristic, note ghi lý do |
| Thiếu torch/transformers | ImportError bị bắt như mọi exception, trượt bậc kế |
| Thiếu opencv | heuristic raise `RuntimeError("opencv-python-headless not installed")`, trượt sang oracle |
| Oracle không có `device` | raise `RuntimeError("oracle backend needs a device client")` |
| Backend trả 0 element (auto, chưa phải bậc cuối) | fall-through, note `"backend: 0 elements"` |
| Backend trả 0 element (bậc cuối hoặc mode cụ thể) | trả rỗng bình thường, downstream tự xử lý |
| Tên backend lạ | raise ValueError, đi cùng đường exception (auto thì trượt tiếp) |
| Mode cụ thể và backend đó fail | thang chỉ có 1 bậc, trả `([], {"backend": "none", ...})` kèm note lỗi |
| Mọi bậc đều fail | `([], {"backend": "none", "latency_ms": 0.0, "note": <lịch sử lỗi>})`; navigator sang tầng self-healing |

Không nhánh nào raise ra ngoài `detect_elements`: hàm luôn trả về tuple, đúng
yêu cầu "demo không được chết" (AD mục 1.3).

## 6. Kiểm thử và bằng chứng

- `ai-multi-agent/tests/test_vision_core.py` (30 test, pass toàn bộ ngày
  26/07/2026) cover phần vocabulary dùng chung của DD-02: schema
  `element()` (test dùng element source `heuristic`/`oracle` xuyên suốt),
  hàm `iou()` qua test `test_from_oracle_uses_containment_not_just_iou`
  (khẳng định IoU thấp khi ground truth có padding, đúng hiện tượng nêu ở
  3.2), và hành vi downstream tiêu thụ output detection (assign_marks,
  text match).
- Bản thân thang `detect_elements` và heuristic CV không có unit test trực
  tiếp trong file này; bằng chứng chất lượng là số đo: recall 47% (threshold
  đơn) lên 74% (fusion, IoU 0.3, GT padding), 96% click-recall
  (`vision/tools/tune_heuristic.py`).
- Bằng chứng E2E: run 5 bước tiếng Việt 5/5 = 100% completion, ~1.3-1.5s mỗi
  bước trên laptop CPU; chaos run đổi theme giữa chừng 6/6 với thang detection
  vẫn giữ perception sống cho tầng heal.
- Tham chiếu benchmark public làm mốc: RT-DETR-R50 53.1 AP / 108 FPS trên
  COCO (CVPR 2024); DETR gốc cần ~500 epochs nên không khả thi trong 3 tuần.

## 7. Giới hạn và hướng mở rộng

- **Heuristic là floor, không phải ceiling** (nói thẳng trong docstring):
  không có semantics, layout dày có thể merge box, label hoàn toàn phụ thuộc
  OCR chạy sau. Đây chính là khoảng trống RT-DETR fine-tuned lấp.
- **Backend rtdetr hiện chưa hoạt động mặc định** vì chưa có checkpoint train
  trên dữ liệu VDP thật (`RTDETR_MODEL` rỗng); hạ tầng autolabel (~1000 ảnh
  COCO trong vài phút) và train/eval đã sẵn ở DD-12, kế hoạch train tuần 2.
- **Ngưỡng heuristic tune trên simulator 1280-wide**; UI thật khác DPI/theme
  có thể cần chỉnh hằng số (hiện phải sửa code, chưa expose config).
- **Recall đo với GT padding ở IoU 0.3** nên chưa so trực tiếp được với các
  benchmark mAP@0.5; eval chuẩn hơn sẽ chạy khi có checkpoint RT-DETR để so
  cùng thước đo.
- Hướng mở rộng: thêm backend mới chỉ là thêm một module trong
  `vision/detect/` và một nhánh trong thang (AD mục 6, khả năng mở rộng);
  ứng viên gần nhất là OmniParser icon detector làm bậc trung gian.
