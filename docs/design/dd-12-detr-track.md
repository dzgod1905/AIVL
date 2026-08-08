# DD-12 — DETR Track: autolabel, train, eval (Detailed Design)

> Một phần của bộ tài liệu thiết kế Vision-Based UI Navigation Agent.
> Kiến trúc tổng thể: [ad.md](ad.md). Danh mục DD: [README.md](README.md).

## 1. Mục đích và phạm vi

DETR track là pipeline offline 3 giai đoạn để tự xây detector chuyên biệt cho
UI AAOS, hiện thực hóa ADR-2 và ADR-3 của [ad.md](ad.md):

1. **Auto-label** (`vision/tools/autolabel.py`): random-walk UI qua device
   gateway, lấy bbox và class miễn phí từ accessibility oracle, ghi dataset
   COCO. Trên simulator oracle là layout ground-truth; trên máy thật là
   `uiautomator dump`.
2. **Train** (`vision/tools/train_rtdetr.py`): fine-tune RT-DETR
   (`PekingU/rtdetr_r50vd`, pretrained COCO) trên dataset đó, ~20 epochs thay
   vì ~500 epochs của DETR gốc.
3. **Eval** (`vision/tools/eval_detector.py`): đo AP@0.5 per class, mAP
   (all-point interpolation), precision/recall tại ngưỡng confidence, và
   click accuracy kiểu ScreenSpot. Đây là nguồn số liệu cho tiêu chí chấm 1
   (element detection accuracy).

Phục vụ trực tiếp tiêu chí 1; gián tiếp tiêu chí 3 vì bbox-safe augmentation
mô phỏng đổi theme/độ sáng/scale mà agent phải chịu được lúc runtime.

**Không thuộc phạm vi**: detection lúc runtime và thang fallback
rtdetr/heuristic/oracle (DD-02); OCR và Set-of-Marks (DD-03); hook chaos của
gateway (DD-01). Ba tool này là CLI chạy tay bởi kỹ sư ML, không phải node
unit của workflow.

## 2. Vị trí trong kiến trúc

Kỹ sư chạy 3 CLI theo thứ tự. `autolabel` là tool duy nhất cần device gateway
(qua `vision.device.DeviceClient`); `train` và `eval` chạy offline trên dataset
đã lưu. Checkpoint được runtime detector (DD-02) nạp qua env `RTDETR_MODEL`.

```mermaid
flowchart LR
    ENG[Ky su ML] --> AL[autolabel CLI]
    AL -->|DeviceClient| GW[Device gateway 8002]
    AL --> DS[(datasets aaos COCO)]
    DS --> TR[train_rtdetr CLI]
    TR --> CK[(checkpoint rtdetr-aaos)]
    DS --> EV[eval_detector CLI]
    CK -. env RTDETR_MODEL .-> RT[vision.detect rtdetr]
    EV --> RT
    EV --> HE[vision.detect heuristic]
```

## 3. Thiết kế chi tiết

### 3.1 Cấu trúc code

| File | Hàm / lớp chính | Trách nhiệm |
|---|---|---|
| `vision/tools/autolabel.py` | `CATEGORIES`, `CAT_ID` | taxonomy 7 class cố định (button, toggle, text, input, list_item, tab, icon) dùng chung autolabel -> train -> eval -> runtime |
| | `main()` | vòng thu thập: đổi theme/layout định kỳ, screenshot + oracle elements, gom COCO, split train/val theo ảnh, ghi `annotations/{train,val}.json` |
| | `_random_walk(device, els)` | 1 action ngẫu nhiên để sang state mới, thiên vị tab (45%) để phủ đủ mọi họ màn hình |
| `vision/tools/train_rtdetr.py` | `main()` | dựng processor + model HF, `TrainingArguments` theo tutorial Roboflow, train + giữ best checkpoint, save model + processor |
| | `CocoDetection` | COCO reader tối giản, trả `{image, target}` đúng format annotation mà HF processor mong đợi |
| | `_build_augment()` | pipeline albumentations bbox-safe (brightness/contrast, HSV, blur, scale) với `BboxParams(format="coco", min_visibility=0.4)` |
| `vision/tools/eval_detector.py` | `main()` | nạp GT + backend detect, gom prediction, in bảng AP/prec/rec per class, mAP, click accuracy |
| | `_class_metrics(...)` | greedy match theo score giảm dần, AP all-point + precision/recall tại `--conf` |
| | `_iou(a, b)` | IoU trên bbox `[x, y, w, h]`, union 0 thì trả 0.0 |
| | `_center_in(pred, gt)` | tâm bbox dự đoán nằm trong GT box (metric grounding kiểu ScreenSpot) |

### 3.2 Luồng xử lý

```mermaid
sequenceDiagram
    autonumber
    participant A as autolabel
    participant G as Device gateway
    A->>G: state kiem tra ket noi, roi reset
    loop moi shot 0 den N
        A->>G: set_theme moi theme-every shot
        A->>G: set_layout moi layout-every shot
        A->>G: screenshot va elements oracle
        A->>A: luu PNG, gom annotation, bo box zero-area
        A->>G: tap tam 1 element ngau nhien
    end
    A->>A: shuffle image id, tach val theo ANH
    A->>A: ghi train.json va val.json COCO
```

- **Autolabel**: mỗi shot lưu 1 PNG + toàn bộ bbox oracle thành COCO
  annotation (type lạ map về `button`, box diện tích 0 bị bỏ). Theme flip
  day/night mỗi `--theme-every` shot, layout flip default/shifted mỗi
  `--layout-every` shot để dataset tự chứa biến thể giao diện. Cuối cùng
  shuffle theo image id (seed cố định) và cắt `--val-ratio` làm val.
- **Train**: `CocoDetection` đọc `annotations/{split}.json`, augment chỉ áp
  cho train; collate đưa PIL image + annotation qua
  `AutoImageProcessor` thành `pixel_values`/`labels`. `Trainer` eval mỗi
  epoch trên val, `load_best_model_at_end` theo `eval_loss`, giữ tối đa 2
  checkpoint, fp16 khi có CUDA. Kết thúc save model + processor về `--out`
  và in luôn lệnh eval tiếp theo.
- **Eval**: chạy offline trên ảnh đã lưu (không cần device). Với mỗi ảnh gọi
  `detect(img)` của backend được chọn, gom prediction theo class (hoặc gộp
  hết thành `obj` khi `--agnostic`). AP tính bằng greedy matching theo score
  giảm dần, mỗi GT chỉ match 1 lần, cộng dồn `precision * delta_recall`
  (all-point, tự cài, không cần pycocotools). Click accuracy: mỗi GT box
  tính là "found" nếu tâm của một prediction đủ confidence rơi vào trong nó.

### 3.3 Quyết định thiết kế đáng chú ý

- **Oracle là "secret weapon"**: accessibility tree đã biết bbox + class của
  mọi element nên ground truth miễn phí, cùng cách OmniParser xây 67k ảnh từ
  DOM (ADR-3). Docstring ghi rõ bẫy trên máy thật: phải lọc node
  `visible-to-user=false` và bounds diện tích 0 trước khi tin
  `uiautomator dump`; oracle simulator chính xác nên code chỉ cần lọc
  zero-area.
- **Split theo ẢNH, không bao giờ theo annotation**: comment trong code nhấn
  mạnh điều này để màn hình trong val là màn hình model chưa từng thấy,
  tránh leak làm số eval đẹp giả tạo.
- **Đổi theme/layout nằm trong lúc thu thập, augment ảnh nằm trong training**:
  docstring autolabel quy định blur/brightness/scale thuộc pipeline
  albumentations bbox-safe, không bake vào dataset; nhờ vậy dataset giữ
  nguyên phân phối thật còn augment có thể tắt bằng `--no-augment`.
- **`ignore_mismatched_sizes=True` là bắt buộc** khi nạp
  `PekingU/rtdetr_r50vd`: thay head 80 class COCO bằng head 7 class của
  taxonomy; thiếu flag này HF sẽ lỗi shape. Kèm bộ hyperparameter theo
  tutorial Roboflow (lr 5e-5, warmup 300, max_grad_norm 0.1, weight_decay
  1e-4); lr là tham số nhạy nhất nên được phơi ra CLI, các giá trị còn lại
  cố định.
- **Bbox-safe augmentation có bẫy im lặng**: docstring `_build_augment` yêu
  cầu luôn visualize vài sample trước khi train dài vì bug format bbox
  (xywh vs xyxy) là lỗi kinh điển không văng exception; `min_visibility=0.4`
  loại box bị crop quá nhiều. `remove_unused_columns=False` cũng là bẫy HF
  Trainer với detection (mặc định True sẽ xóa cột ảnh).
- **Eval tự chứa + chế độ agnostic**: AP all-point tự cài để headline number
  không phụ thuộc pycocotools; `--agnostic` gộp mọi class thành `obj` làm
  "fair mode" cho heuristic backend vốn không phân loại, khớp với click
  accuracy kiểu ScreenSpot vốn cũng class-agnostic.

## 4. Interface

### 4.1 Input / Output

Chữ ký CLI thật (argparse):

```text
python -m vision.tools.autolabel     --out datasets/aaos --shots 300
    [--val-ratio 0.15] [--theme-every 7] [--layout-every 23] [--seed 0]
python -m vision.tools.train_rtdetr  --dataset datasets/aaos --out checkpoints/rtdetr-aaos
    [--model PekingU/rtdetr_r50vd] [--epochs 20] [--batch 8] [--lr 5e-5] [--no-augment]
python -m vision.tools.eval_detector --dataset datasets/aaos
    [--split val] [--backend heuristic|rtdetr] [--iou 0.5] [--conf 0.3]
    [--agnostic] [--limit 0]
```

Dataset COCO trên đĩa (contract giữa 3 tool):

```json
{
  "info": {"description": "...", "date_created": "YYYY-MM-DD"},
  "categories": [{"id": 0, "name": "button"}, "... 7 class"],
  "images": [{"id": 0, "file_name": "img_000000.png", "width": 0, "height": 0}],
  "annotations": [{"id": 0, "image_id": 0, "category_id": 0,
                   "bbox": [1, 2, 3, 4], "area": 12, "iscrowd": 0}]
}
```

Hàm nội bộ chính: `CocoDetection.__getitem__` trả
`{"image": PIL.Image, "target": {"image_id": int, "annotations": [...]}}`;
`collate(batch)` trả `{"pixel_values", "labels"}`. Eval gọi backend qua contract
`detect(img) -> [{"bbox": [x, y, w, h], "type": str, "confidence": float}]`
(module `vision.detect.heuristic` hoặc `vision.detect.rtdetr`). Output eval là
bảng console: AP@IoU, prec, rec, GT per class, dòng `mAP@IoU` và dòng
`click accuracy: hits/total = %`.

### 4.2 Cấu hình

| Loại | Tên | Vai trò |
|---|---|---|
| env | `AUTOMATION_SERVER_URL` | địa chỉ gateway cho `DeviceClient` (mặc định :8002); đổi 1 biến là autolabel chạy trên máy thật/VDP |
| env | `AUTOMATION_API_TOKEN` | bearer token gateway nếu bật |
| env | `RTDETR_MODEL` | trỏ runtime detector và backend `rtdetr` của eval vào checkpoint vừa train |
| CLI autolabel | `--shots`, `--val-ratio`, `--theme-every`, `--layout-every`, `--seed` | kích thước dataset, tỷ lệ val, nhịp đổi theme/layout, tái lập split |
| CLI train | `--model`, `--epochs`, `--batch`, `--lr`, `--no-augment` | checkpoint gốc và hyperparameter phơi ra ngoài |
| CLI eval | `--split`, `--backend`, `--iou`, `--conf`, `--agnostic`, `--limit` | chọn split/backend, ngưỡng IoU và confidence, chế độ class-agnostic, chạy nhanh trên subset |

Ba tool không có per-step params trong builder vì không phải node unit; cấu
hình per-step chỉ tồn tại ở phía runtime detector (DD-02).

## 5. Xử lý lỗi và fallback

| Tình huống | Hành vi (theo code) |
|---|---|
| Gateway không kết nối được lúc autolabel khởi động | in `device gateway unreachable` ra stderr, exit code 1 |
| `set_layout` ném `DeviceError` (máy thật không có layout hook) | nuốt exception, tiếp tục thu thập, chỉ mất biến thể layout |
| Oracle trả box diện tích 0 (artifact uiautomator) | bỏ qua annotation đó |
| Element type ngoài taxonomy | map về `button` (CAT_ID.get default) |
| Random walk không còn element tap được | bỏ lượt, sang shot kế tiếp |
| Ảnh train không có annotation | bỏ qua augment cho ảnh đó (tránh albumentations lỗi với bboxes rỗng) |
| Thiếu extra `detr` (torch/transformers) | import nằm trong `main()` nên chỉ fail khi thật sự train; `--help` vẫn chạy |
| Eval: class không có prediction nào | `preds_by_class.get(key, [])` -> AP 0, không crash |
| Eval: IoU với union 0 hoặc `n_gt` 0 | trả 0.0 / recall chia `max(1, n_gt)` |
| Eval: `--limit 0` | hiểu là chạy toàn bộ ảnh của split |

Fallback lớn nhất nằm ngoài file này nhưng là lý do tồn tại của track: nếu
checkpoint chưa sẵn sàng, runtime tự trượt về heuristic rồi oracle (ADR-2),
demo không chết.

## 6. Kiểm thử và bằng chứng

- **Unit tests**: 30 test trong `ai-multi-agent/tests/test_vision_core.py`
  pass (đo 26/07/2026). Ba CLI này chưa có unit test riêng cho phần toán
  metric; test liên quan gần nhất là
  `test_from_oracle_uses_containment_not_just_iou`, ghi nhận đúng đặc điểm
  oracle box có padding khiến IoU thấp dù chứa trọn glyph, cùng lý do eval
  dùng thêm click accuracy thay vì chỉ IoU.
- **Số liệu đo thật (simulator, laptop CPU, 26/07/2026)**: heuristic detector
  fusion 3 cue đạt recall ~74% (từ 47% khi mới 1 cue) đo bằng
  `eval_detector` ở IoU 0.3 với GT oracle có padding; theo click accuracy
  đạt 96% (đo bằng `vision/tools/tune_heuristic.py`), đúng metric quyết định
  việc tap trúng. Lưu ý mặc định CLI là
  IoU 0.5, số 74% đo với `--iou 0.3` và `--agnostic`.
- **Auto-label throughput**: ~1000 ảnh COCO trong vài phút trên simulator.
- **Đường đi số liệu -> báo cáo BTC**: bảng console của `eval_detector`
  (AP per class, mAP@IoU, click accuracy) là bằng chứng cho tiêu chí 1 theo
  ánh xạ ở ad.md mục 7; con số được trích vào summary report (DD-10) và
  slide pitch. Benchmark public làm mốc so sánh khi trình bày: GPT-4o 0.8%
  ScreenSpot-Pro (VLM thuần grounding kém), RT-DETR-R50 53.1 AP / 108 FPS
  COCO (CVPR 2024), DETR gốc cần ~500 epochs.

## 7. Giới hạn và hướng mở rộng

Giới hạn thật hiện tại:

- Checkpoint RT-DETR chưa train trên dữ liệu VDP thật (rủi ro đã ghi ở ad.md
  mục 8); hạ tầng autolabel/train/eval đã sẵn, demo đang sống bằng heuristic.
- Chọn best checkpoint theo `eval_loss`, không phải mAP: đơn giản và không
  cần compute_metrics tùy biến, nhưng loss thấp nhất chưa chắc mAP cao nhất.
- Dataset chỉ có màn hình simulator; máy thật cần bước lọc node uiautomator
  mà code hiện chưa làm (docstring mới chỉ ghi chú cách làm).
- Phần toán AP/IoU/click trong `eval_detector` chưa có unit test đối chứng
  với pycocotools.
- `_random_walk` không có cơ chế thoát khỏi màn hình ngõ cụt ngoài xác suất;
  độ phủ màn hình phụ thuộc bias 45% vào tab.

Bước tiếp theo:

- Chạy autolabel trên UI VDP/CarSky thật (vài giờ, theo ước lượng ad.md) rồi
  train tuần 2; thêm bước lọc `visible-to-user=false` cho backend adb.
- Thêm `compute_metrics` tính mAP per epoch để chọn best checkpoint theo mAP.
- Cross-check AP tự cài với pycocotools trên 1 dataset nhỏ, đóng thành test.
- Visualize tự động N sample sau augment (hiện là khuyến cáo thủ công trong
  docstring) để chặn bug bbox-format trước khi tốn giờ GPU.
- Export checkpoint sang ONNX cho mục tiêu 0.6-0.8 s/frame của ad.md mục 6.
