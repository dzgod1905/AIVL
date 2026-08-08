# Vision Handbook — Kiến thức Computer Vision từ cơ bản đến chuyên sâu, map thẳng vào code

Tài liệu học cho người phụ trách core CV của đội. Mỗi khái niệm đều chỉ ra
**file/hàm cụ thể trong repo** nơi nó được dùng — học đến đâu, mở code đối
chiếu đến đó. Đọc tuần tự lần đầu; sau đó dùng như từ điển tra cứu khi chuẩn
bị thuyết trình (kết hợp [vision-presentation.md](vision-presentation.md)).

---

## 0. Bức tranh lớn: agent "nhìn" UI như thế nào

Con người dùng HMI ô tô qua vòng lặp: **nhìn màn hình → hiểu các nút → quyết
định → chạm → nhìn lại xem có tác dụng chưa**. Hệ của chúng ta tái tạo đúng
vòng lặp đó bằng 4 năng lực:

| Năng lực người | Năng lực máy | Module |
|---|---|---|
| Nhìn thấy các nút | Object detection | `vision/detect/` |
| Đọc chữ trên nút | OCR | `vision/ocr.py` |
| Quyết định bấm gì | Planning (LLM / rules) | `vision/planner.py` |
| Chạm | Execution (tap/swipe/text) | `vision/executor.py` |
| Kiểm tra kết quả | Verification (diff + text + signal) | `vision/verifier.py` |
| Xoay xở khi lạ mắt | Self-healing | `vision/healer.py` |

Điểm quyết định kiến trúc (nhớ kỹ để trả lời giám khảo): chúng ta **tách
perception khỏi reasoning**. Model detect chuyên biệt lo "ở đâu", LLM chỉ lo
"chọn cái nào" trên danh sách đã đánh số (Set-of-Marks). Vì sao không đưa
thẳng screenshot cho LLM/VLM tự bấm? Vì số liệu benchmark nói không: trên
ScreenSpot-Pro (UI chuyên nghiệp, độ phân giải cao), **GPT-4o chỉ đạt 0.8%**
grounding accuracy, Claude Computer Use 17.1%; model chuyên biệt tốt nhất
(UI-TARS-1.5) cũng chỉ 61.6%. Trong khi OmniParser (detector + GPT-4o) đạt
39.6 — hơn GPT-4o thuần gần 50 lần. Kiến trúc detection-first chính là
blueprint của OmniParser (Microsoft), thay YOLOv8 của họ bằng RT-DETR của
chúng ta.

---

## 1. Ảnh số và CV cổ điển (nền tảng phải chắc)

### 1.1 Ảnh là gì với máy

Ảnh màu = tensor `H x W x 3` (3 kênh RGB, mỗi pixel 0–255). Ảnh xám
(grayscale) = `H x W`, mỗi pixel một cường độ sáng. Hầu hết thuật toán CV cổ
điển chạy trên ảnh xám vì cấu trúc (cạnh, hình khối) nằm ở cường độ, không
nằm ở màu.

*Trong code*: `vision/detect/heuristic.py` dòng đầu của `detect()` —
`cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)`. Lưu ý OpenCV dùng thứ tự kênh BGR
(lịch sử), nên có bước đảo `[:, :, ::-1]` từ RGB của Pillow.

### 1.2 Thresholding — tách "hình" khỏi "nền"

Threshold: pixel sáng hơn ngưỡng T → trắng, còn lại → đen. Ngưỡng **toàn cục**
chết ngay khi ảnh có vùng sáng vùng tối; **adaptive threshold** tính ngưỡng
riêng cho từng vùng lân cận (ở đây: trung bình cửa sổ 31x31 trừ hằng số 8) nên
sống được với mọi độ sáng nền.

Vì sao chạy **cả hai chiều** (BINARY và BINARY_INV)? Theme sáng có chữ tối
trên nền sáng; theme tối ngược lại. Mỗi chiều "nhìn thấy" một theme.

*Trong code*: `heuristic.py`, cue 3 — vòng `for thr_type in (THRESH_BINARY,
THRESH_BINARY_INV)`.

### 1.3 Edge detection (Canny) — nhìn thấy đường viền

Canny (1986, vẫn là chuẩn công nghiệp): làm mượt Gaussian → tính gradient
(đạo hàm cường độ theo x,y) → non-maximum suppression (giữ đỉnh gradient
mỏng 1 pixel) → hysteresis với 2 ngưỡng (40/130 trong code): cạnh mạnh giữ
chắc, cạnh yếu chỉ giữ nếu nối với cạnh mạnh.

Vì sao cần Canny khi đã có threshold? Bài học đo được từ chính repo này: UI
theme sáng có card TRẮNG trên nền XÁM NHẠT — chênh lệch cường độ quá nhỏ cho
threshold, nhưng đường viền (gradient) vẫn tồn tại. Kết quả đo: fusion 3 cue
nâng recall 47% → 74% (IoU 0.3, GT có padding) và đạt 96% theo click-recall —
tái lập bằng `python -m vision.tools.tune_heuristic` (simulator, 2 theme x 5
màn hình).

*Trong code*: `heuristic.py` cue 1, và pass riêng cho dải navbar (kernel nhỏ
hơn để 5 tab không dính thành một khối — khối full-width sẽ bị filter
`MAX_W_FRAC` giết).

### 1.4 Morphology — dọn dẹp mask nhị phân

- **Dilate** (giãn): phình vùng trắng, nối các nét chữ gần nhau thành một khối.
- **Close** (đóng = dilate rồi erode): lấp khe hở nhỏ, giữ nguyên kích thước
  tổng thể.
Kernel hình chữ nhật nằm ngang (13x7, 15x9) vì chữ/label UI trải theo chiều
ngang — ta muốn nối các ký tự cùng dòng, không nối hai dòng khác nhau.

*Trong code*: `heuristic.py` — `cv2.morphologyEx(..., MORPH_CLOSE, ...)` ở cả
3 cue.

### 1.5 Connected components & contours — từ mask ra bounding box

- `connectedComponentsWithStats`: gán nhãn từng vùng trắng liên thông, trả về
  luôn bbox + diện tích từng vùng. Dùng cho mask "đặc" (threshold, saturation).
- `findContours` + `boundingRect`: lấy đường bao ngoài. Dùng cho edge map vì
  vùng viền là RỖNG bên trong — nếu lọc theo tỉ lệ lấp đầy (`area/(w*h)`) như
  component thì viền card sẽ bị vứt (đây chính là bug làm theme sáng chỉ đạt
  23% recall trước khi sửa).

*Trong code*: `heuristic.py` — cue 1 dùng contours (không lọc fill), cue 2/3
dùng components (có lọc fill 0.3/0.15 để loại nhiễu).

### 1.6 HSV và saturation — cue thứ ba

RGB trộn lẫn "màu gì" với "sáng bao nhiêu". HSV tách: Hue (màu), Saturation
(độ rực), Value (độ sáng). Nút accent (toggle bật, tab đang chọn) RỰC màu
trong khi nền/label xám — ngưỡng kênh S > 60 tách chúng ra sạch sẽ bất kể
theme.

*Trong code*: `heuristic.py` cue 2.

### 1.7 IoU, dedup và NMS

**IoU (Intersection over Union)** = diện tích giao / diện tích hợp của 2 box —
thước đo "trùng nhau" chuẩn của mọi hệ detection (0 = rời nhau, 1 = trùng
khít). Ba cue chạy độc lập nên một nút có thể ra 2–3 box → **dedup**: giữ box
to trước, vứt box IoU > 0.55 với box đã giữ, vứt box lồng hẳn trong box đã giữ
(trừ khi box ngoài to hơn 4 lần — giữ được cả card lẫn toggle bên trong).
Đây là dạng thủ công của **NMS (Non-Maximum Suppression)** mà YOLO phải chạy
sau mỗi inference — và là thứ DETR-family KHÔNG cần (xem 3.4).

*Trong code*: `heuristic.py::_dedup`, `_iou`, `_contains`.

### 1.8 Giới hạn của CV cổ điển — và vì sao vẫn giữ nó

Heuristic detector không hiểu ngữ nghĩa (không biết box nào là toggle thật),
lớp đoán từ hình học (`_guess_type`) chỉ đúng kiểu "tương đối". Nhưng nó chạy
mọi nơi không cần GPU, không cần train — nên nó là (a) đường demo mặc định,
(b) tầng backup khi RT-DETR miss (self-healing T1), (c) minh chứng ta hiểu
CV từ gốc chứ không chỉ gọi model. Câu chuyện recall 47%→74% (96%
click-recall) nhờ fusion 3 cue là material thuyết trình tốt: biết ĐO, biết
CHẨN ĐOÁN, biết SỬA.

---

## 2. Object detection hiện đại: khái niệm và thước đo

### 2.1 Định nghĩa bài toán

Input: ảnh. Output: tập `{bbox, class, confidence}`. Khác classification
(1 nhãn/ảnh) và segmentation (nhãn/pixel). Với UI: các class là taxonomy
`button, toggle, text, input, list_item, tab, icon` — khai báo MỘT nơi tại
`vision/tools/autolabel.py::CATEGORIES` và dùng xuyên suốt train/eval/runtime.

### 2.2 Precision / Recall / AP / mAP (phải thuộc để báo cáo)

Một prediction là **TP** nếu IoU với một ground-truth ≥ ngưỡng (thường 0.5)
và ground-truth đó chưa bị prediction khác "nhận". Từ đó:

- **Precision** = TP / (TP+FP): trong những gì model nói có, bao nhiêu đúng.
- **Recall** = TP / (TP+FN): trong những gì thật sự có, model tìm được bao nhiêu.
- **AP (Average Precision)**: diện tích dưới đường precision–recall khi quét
  ngưỡng confidence từ cao xuống thấp — một con số tóm cả trade-off.
- **mAP@0.5** = trung bình AP các class tại IoU 0.5. **mAP@0.5:0.95** (chuẩn
  COCO) = trung bình thêm trên các ngưỡng IoU 0.5→0.95 — khắt khe hơn về độ
  khít box.

*Trong code*: `vision/tools/eval_detector.py::_class_metrics` cài AP
all-point interpolation từ đầu (không cần pycocotools) — đọc hàm này một lần
là hiểu bản chất AP.

### 2.3 Click accuracy — thước đo NGHIỆP VỤ

Với agent bấm nút, box lệch 5px không sao miễn là **tâm box rơi trong nút
thật** → metric "predicted center inside GT bbox" (chuẩn benchmark
ScreenSpot). Bài học thực tế từ repo: tab navbar detect được box CHỮ (97x26)
nhỏ hơn box tab thật (168x66) → IoU 0.23 bị tính "miss" dù tap chắc chắn
trúng. Kết luận khi báo cáo: đưa CẢ mAP (chuẩn học thuật) LẪN click accuracy
(chuẩn nghiệp vụ).

*Trong code*: `eval_detector.py::_center_in` + phần `click accuracy` trong
`main`.

---

## 3. Từ CNN đến Transformer đến DETR (phần "của bạn" — nắm sâu nhất)

### 3.1 CNN detector 2 thế hệ trước DETR

- **Two-stage (Faster R-CNN)**: sinh region proposal rồi phân loại từng vùng.
  Chính xác, chậm.
- **One-stage (YOLO/SSD/RetinaNet)**: chia ảnh thành lưới, mỗi ô đoán box
  quanh các **anchor** (box mẫu định trước). Nhanh, nhưng cần thiết kế anchor
  + NMS hậu xử lý.

Cả hai đều là pipeline nhiều mảnh ghép thủ công (anchor, NMS, gán nhãn
positive/negative theo IoU...).

### 3.2 Attention và Transformer trong 1 phút

Self-attention: mỗi phần tử tạo (Query, Key, Value); độ chú ý = softmax(QKᵀ/√d)
nhân V — cho phép MỌI phần tử nhìn MỌI phần tử khác trong một bước (long-range
context), khác CNN chỉ nhìn lân cận qua nhiều lớp. Với UI: một icon nhỏ dễ
nhận ra hơn khi "thấy" cả hàng nút xung quanh — đó là lợi thế lý thuyết của
DETR-family với small object trên UI.

### 3.3 DETR (Facebook, 2020): detection là "set prediction"

Ý tưởng đột phá: bỏ anchor, bỏ NMS. Kiến trúc:

```
ảnh → CNN backbone (ResNet-50) → flatten thành sequence
    → Transformer encoder (self-attention toàn ảnh)
    → Transformer decoder với N object queries (N=100/300 "câu hỏi" học được,
      mỗi query hỏi "có object nào ở đâu đó không?")
    → mỗi query ra (class, box); query thừa ra "no object"
```

Huấn luyện bằng **bipartite matching (thuật toán Hungarian)**: ghép 1–1
prediction ↔ ground-truth sao cho tổng loss nhỏ nhất, rồi chỉ phạt theo cặp đã
ghép. Chính phép ghép 1–1 này khiến model TỰ HỌC không đoán trùng → không cần
NMS.

**Điểm yếu chí mạng**: hội tụ cực chậm — ~500 epochs trên COCO (so với 12
của Faster R-CNN); attention khởi tạo "nhìn đều mọi nơi" nên mất rất lâu để
học tập trung. Với hackathon 3 tuần: loại.

### 3.4 Dòng cải tiến và RT-DETR (lựa chọn của đội)

- **Deformable DETR**: attention chỉ sample K=4 điểm quanh reference point +
  multi-scale feature → ~50 epochs, tốt cho object nhỏ.
- **Conditional/DAB/DINO-DETR**: cải tiến query thành anchor box động, thêm
  denoising training → 12–50 epochs.
- **RT-DETR (Baidu, CVPR 2024)**: hybrid encoder tách xử lý trong-scale và
  hợp nhất đa-scale + chọn query theo uncertainty → **real-time đầu tiên của
  DETR-family**: RT-DETR-R50 đạt 53.1% AP / 108 FPS trên COCO, vượt
  DINO-Deformable-DETR cùng backbone 2.2 AP và nhanh hơn ~21 lần. Có sẵn trên
  HuggingFace (`PekingU/rtdetr_r50vd`) → fine-tune ~20 epochs là dùng được.
- **RF-DETR (Roboflow, 2025)**: backbone DINOv2, SOTA COCO cho real-time —
  ứng viên nâng cấp nếu dư thời gian.

So với YOLO (câu hỏi giám khảo chắc chắn hỏi — trả lời trung thực):
OmniParser dùng YOLOv8 vì nhanh và chín. RT-DETR hiện đã **bắt kịp/vượt YOLO
cả tốc độ lẫn accuracy** trên COCO, giữ được tinh thần end-to-end (không
NMS), và có bằng chứng học thuật cho GUI (UI-DETR, HCII 2024 — cải tiến
Anchor DETR cho GUI component, báo vượt YOLO trên VINS dataset). Chọn
RT-DETR = vừa đúng sở trường DETR của đội, vừa không thua thiệt kỹ thuật.

*Trong code*: `vision/detect/rtdetr.py` (inference qua
`AutoModelForObjectDetection` + `post_process_object_detection` — không cần
NMS thủ công), `vision/tools/train_rtdetr.py` (fine-tune).

### 3.5 Fine-tuning thực dụng (đọc kỹ trước khi bấm train)

Hyperparameters trong `train_rtdetr.py` lấy theo tutorial Roboflow chính thức
cho RT-DETR (đạt ~0.89 mAP trên dataset custom, ~30 phút trên Colab T4):
`lr=5e-5, epochs=20, warmup=300, max_grad_norm=0.1, weight_decay=1e-4`.
Những điều dễ chết người:

1. **`ignore_mismatched_sizes=True`** khi đổi head 80 class COCO sang 7 class
   UI — bắt buộc, không thì crash hoặc tệ hơn: học sai.
2. **Bbox-safe augmentation**: albumentations phải khai đúng
   `BboxParams(format="coco")`; sai format là bbox trôi âm thầm, model học
   rác. LUÔN visualize vài mẫu augment trước khi train dài.
3. **Learning rate của DETR-family cực nhạy** (với DETR gốc, 1e-4 cho map50
   ~99% trong khi 2e-4 và 5e-5 lại về ~0 trên cùng dataset — ví dụ có thật từ
   HF cookbook). Đừng "tiện tay" chỉnh lr.
4. **Class imbalance**: icon/toggle ít hơn text/button nhiều → xem confusion
   per-class trong eval, cân nhắc oversample màn hình giàu icon.
5. `num_queries` mặc định 300 > số element mỗi màn UI (<100) → đủ, không đụng.

### 3.6 Dataset — "vũ khí bí mật" auto-labeling

Public để tham chiếu taxonomy/benchmark: **RICO** (~9.7k app Android, 72k
screen), **VINS** (2.7k screenshot, 7 class; baseline mAP 74.15%, class Icon
khó nhất ~29–33% AP — số này dùng để đối chiếu khi báo cáo), **ScreenSpot**
(benchmark grounding).

Của đội: accessibility tree đã BIẾT SẴN bbox + class của mọi element →
ground truth miễn phí. `vision/tools/autolabel.py` random-walk UI, mỗi bước
lưu screenshot + oracle elements thành COCO, tự đổi theme mỗi 7 shot và layout
mỗi 23 shot (robustness nằm ngay trong dataset). 1.000 ảnh gán nhãn trong vài
phút, 0 công gán tay. Trên thiết bị thật thay oracle sim bằng
`uiautomator dump` (lọc node ẩn, bbox 0 diện tích — XML đôi khi lệch
screenshot).

Chi tiết quan trọng trong code: **split train/val theo ẢNH** (không theo
annotation) để màn hình trong val là màn hình chưa nhìn thấy — tránh leak.

---

## 4. OCR — cho box biết "nó viết gì"

Detection trả lời Ở ĐÂU, OCR trả lời VIẾT GÌ; planner cần cả hai ("bat AC"
phải khớp toggle có nhãn "AC"). OCR 2 pha: text detection (tìm vùng chữ —
PaddleOCR dùng DBNet) + text recognition (đọc vùng — SVTR). PaddleOCR chính
xác hơn Tesseract trên UI (chữ nhỏ, render phẳng), đổi lại cài nặng hơn.

Thiết kế trong repo (`vision/ocr.py`): ladder `paddle → tesseract → oracle`,
mỗi element ghi `text_source` — chạy fallback nào là khai báo minh bạch nấy.
Kỹ thuật đáng nhớ ở `_assign_words`: gán từ cho element NHỎ NHẤT chứa tâm
từ (không phải element đầu tiên), và từ "mồ côi" được gán cho element gần
nhất trong 60px (label thường nằm NGOÀI box toggle). Ở `_from_oracle`: match
bằng **max(IoU, containment)** vì box chữ heuristic ôm sát glyph còn box
oracle có padding — IoU thuần under-match (bug có thật, đã đo và sửa trong
repo này).

---

## 5. VLM, grounding và Set-of-Marks (linh hồn của kiến trúc)

### 5.1 Thuật ngữ

- **VLM (Vision-Language Model)**: LLM nhận được cả ảnh (GPT-4o, Claude,
  Gemini, Qwen-VL...).
- **Grounding**: từ mô tả ngôn ngữ ("nút tăng nhiệt độ ghế lái") ra VỊ TRÍ
  cụ thể trên ảnh. Đây là mắt xích yếu nhất của VLM thuần.

### 5.2 Số liệu phải thuộc lòng (để bảo vệ kiến trúc)

ScreenSpot-Pro (UI chuyên nghiệp, full-screen):

| Model | Grounding accuracy |
|---|---|
| GPT-4o | **0.8%** |
| Claude Computer Use | 17.1% |
| OS-Atlas-7B | 18.9% |
| UGround-V1-7B | 16.5% |
| UI-TARS-1.5 (tốt nhất) | 61.6% |
| **OmniParser + GPT-4o** | **39.6** (từ 0.8 của GPT-4o thuần) |

ScreenSpot-v2 (dễ hơn): model chuyên biệt đạt 87–91%. Kết luận: để LLM tự đọc
tọa độ là rủi ro không thể chấp nhận trong automotive; detect trước rồi cho
LLM CHỌN SỐ là cách OmniParser chứng minh hiệu quả.

### 5.3 Set-of-Marks (SoM)

Vẽ badge số lên từng element rồi hỏi model "chọn số mấy?". Paper SoM
(Microsoft): GPT-4V + SoM zero-shot vượt cả model fine-tuned chuyên grounding
trên RefCOCOg. Cơ chế: chuyển bài toán từ "hồi quy tọa độ" (LLM kém) thành
"chọn ID trong danh sách" (LLM giỏi). Số sai bị guardrail bắt được; tọa độ
sai thì chỉ biết khi đã bấm nhầm.

*Trong code*: `vision/som.py` — `assign_marks` (đánh số theo thứ tự đọc ổn
định: hàng 40px trên xuống, trái sang — cùng màn hình luôn cùng cách đánh
số), `draw_som` (ảnh evidence + input cho VLM heal), `element_table` (dạng
text cho prompt).

### 5.4 Guardrails quanh LLM (câu trả lời cho "LLM hallucinate thì sao?")

`vision/planner.py::_validate`: action phải thuộc tập đóng
{CLICK, INPUT, SWIPE, WAIT, VERIFY, DONE}; `target_element_id` phải TỒN TẠI
trong danh sách đã detect; INPUT phải có value; WAIT bị chặn 0–30s; JSON hỏng
→ rơi xuống rule engine. LLM không có đường nào đưa tọa độ bịa xuống thiết bị.
Cộng thêm `vision/types.py::PlanAction` (pydantic) validate schema + clamp
`repeat` 1–30.

### 5.5 Rule-based planner — vì sao vẫn cần khi đã có LLM

1. Demo không bao giờ chết vì hết quota/mất mạng.
2. Deterministic → debug được, đo được.
3. Là đích fallback của guardrails.

Kỹ thuật đáng kể trong `planner.py`: chuẩn hóa tiếng Việt không dấu
(`norm()` — NFD rồi bỏ combining marks, đ→d) để "Điều hòa" khớp "dieu hoa";
bảng SYNONYMS ánh xạ khái niệm Việt/Anh sang nhãn trên màn hình; intent
**value-seeking** (`_plan_value_seek`): "dat nhiet do 22" đọc giá trị hiện
tại từ element text, tính `repeat = |target - current| / 0.5` rồi bấm +/-
đúng số lần — và nếu giá trị ĐÃ ĐÚNG thì trả action VERIFY (không bấm thừa).

---

## 6. Vòng lặp agent và Self-Healing (tiêu chí adaptability)

### 6.1 Vòng lặp chuẩn của mọi UI agent 2024–2026

`observe → ground → decide → act → verify → recover`. Trong repo:
`vision/navigator.py::_run_step` — đọc hàm này từ trên xuống là thấy nguyên
vòng lặp, mỗi pha một block có comment.

Chi tiết hay bị hỏi: **chờ UI ổn định** trước khi chụp "after" — không sleep
mù mà poll 2 frame liên tiếp giống nhau (`device.py::wait_settled`), vì
animation đang chạy sẽ đầu độc pixel-diff của verifier.

### 6.2 Verification 3 lớp — "Data + Vision"

`vision/verifier.py`: (1) pixel diff (numpy, ngưỡng calibrated 0.02% — một
glyph đổi "22.0"→"20.0" đo được ~0.04%); (2) expected text trên màn hình mới
(match không dấu, hiểu dạng "AC ON" = nhãn+state, hiểu số "20.0");
(3) **vehicle signal**: map câu lệnh → VHAL property (bat AC →
`HVAC_AC_ON=true`...) rồi so với `GET /device/vhal`. Luật: check ngữ nghĩa
quyết định khi có; diff chỉ quyết khi không có gì khác. Mapping cố tình
BẢO THỦ — thà thiếu check còn hơn fail oan bước đúng.

Ý nghĩa automotive: UI hiển thị 20 độ chưa chắc xe ĐANG đặt 20 độ. Đối chiếu
tầng tín hiệu (VHAL/CAN) là điều một test engineer thật phải làm — và là
cross-vertical bonus của đề.

### 6.3 Self-Healing 4 tầng

Triết lý: rẻ trước, đắt sau; mọi lần heal đều ghi `heal_event` vào log để
CHẤM ĐƯỢC adaptability.

| Tầng | Làm gì | Chi phí | Code |
|---|---|---|---|
| T1 | Re-detect: backend thay thế + upscale 1.5x (icon nhỏ — bài học "any resolution" của Ferret-UI) | rẻ, local | `healer.tier1_redetect` |
| T2 | Match theo text OCR, bỏ type prior/threshold | rẻ, local | `tier2_text_match` |
| T3 | VLM nhìn ảnh SoM chọn ID | 1 call LLM | `tier3_vlm` |
| T4 | Re-plan toàn bộ với ngữ cảnh lỗi | 1 call LLM / rules nới lỏng | `tier4_replan` |

Kết quả thực đo trong repo (run chaos, simulator): đổi theme ngày→đêm giữa
run 6 bước → 6/6 thành công, 1 bước được T4 cứu (`steps_saved_by_healing=1`).

### 6.4 Chaos hook — demo adaptability chủ động

`navigator.py::_trigger_chaos`: config `chaos=theme|layout` tự đổi giao diện ở
giữa run. Layout "shifted" đảo thứ tự navbar — script tọa độ cứng chết ngay,
agent vision re-detect nên sống. Đây là demo 30 giây thuyết phục nhất về
adaptability.

---

## 7. Kiến trúc hệ thống (đọc để trả lời câu hỏi tích hợp)

- **Contract là ranh giới**: AI side chỉ biết `/device/*`
  (`vision/device.py`). Sim hay ADB hay VDP thật là chuyện sau contract —
  đổi `DEVICE_BACKEND`/`AUTOMATION_SERVER_URL`, không đổi code AI.
- **Unit tự mô tả**: mỗi tool khai `SPEC` (params tự render trong builder),
  đăng ký 1 dòng trong `node/registry.py` → catalog/queue/validation tự
  derive (xem `docs/adding-a-tool.md`).
- **Evidence-first**: mọi screenshot/quyết định/heal đều xuống
  `artifacts/<run>/`; report HTML tự chứa (ảnh nhúng base64) mở được ở bất kỳ
  đâu.
- **Honest observability**: `source`/`text_source`/`backend` trong mọi
  output — không bao giờ "giả vờ vision" khi đang chạy oracle.

## 8. Bảng thuật ngữ nhanh

| Thuật ngữ | Nghĩa 1 dòng |
|---|---|
| bbox | hộp chữ nhật [x, y, w, h] bao quanh object |
| IoU | giao/hợp diện tích 2 box (0–1) |
| mAP@0.5 | trung bình AP các class tại ngưỡng IoU 0.5 |
| NMS | hậu xử lý loại box trùng (DETR không cần) |
| anchor | box mẫu định trước của YOLO/SSD (DETR không cần) |
| object query | "câu hỏi" học được của DETR decoder, mỗi query ra 1 object |
| Hungarian matching | ghép 1–1 prediction↔GT khi train DETR |
| grounding | từ mô tả ngôn ngữ ra vị trí trên ảnh |
| SoM | Set-of-Marks — đánh số element cho LLM chọn |
| oracle | nguồn ground-truth không-vision (accessibility tree) |
| VHAL | Vehicle HAL — tầng property tín hiệu xe của AAOS |
| completion rate | % bước thành công / tổng bước |
| self-healing | tự phục hồi khi bước thất bại (4 tầng) |
