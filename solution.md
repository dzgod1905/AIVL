# Phương pháp luận hoàn chỉnh cho đề tài "Vision-Based UI Navigation Agent" — FPT AI Automotive Hackathon 2026

## TL;DR
- **Kiến trúc thắng cuộc**: chọn hướng **detection-first + LLM reasoning kiểu OmniParser** (DETR/RT-DETR detect element → Set-of-Marks → LLM chọn), KHÔNG dùng pure VLM end-to-end và KHÔNG phụ thuộc hoàn toàn vào UI hierarchy. Đây là cách duy nhất ăn trọn cả 3 tiêu chí BTC (accuracy nhận diện, task completion rate, adaptability/self-healing) đồng thời tôn trọng yêu cầu "vision-based".
- **Phần DETR của bạn**: dùng **RT-DETR (PekingU/rtdetr_r50vd) thay vì DETR gốc** để né vấn đề hội tụ 500 epochs; tự sinh dataset AAOS tự động bằng `uiautomator dump` (bounding box từ accessibility tree) — đây là "vũ khí bí mật" cho phép có hàng nghìn ảnh gán nhãn miễn phí trong vài giờ.
- **Điểm ăn giám khảo**: demo self-healing trực tiếp (đổi theme ngày/đêm hoặc đổi layout rồi agent vẫn chạy), verification chéo qua CAN/VHAL signal (`inject-vhal-event`), và báo cáo completion-rate định lượng với evidence screenshots.

## Key Findings

1. **State-of-the-art 2024–2026 hội tụ về mô hình 2 lớp**: (a) lớp perception/grounding chuyên biệt (OmniParser dùng YOLOv8 fine-tuned + Florence-2 caption; UGround/OS-Atlas/UI-TARS dùng VLM huấn luyện riêng), và (b) lớp reasoning/planning bằng LLM. Với đội nhỏ 3 tuần, tái tạo pipeline OmniParser (detector + LLM) là khả thi và trực tiếp khớp phần việc DETR của bạn.

2. **Pure VLM end-to-end chưa đủ tin cậy cho click chính xác**: trên ScreenSpot-Pro (UI độ phân giải cao/chuyên nghiệp, full-screen uncropped), GPT-4o chỉ đạt **0.8%** grounding accuracy, Claude Computer Use 17.1%; ngay cả các model open-source chuyên biệt 7B cũng thấp (OS-Atlas-7B 18.9%, UGround-V1-7B 16.5%). Model tốt nhất UI-TARS-1.5 cũng chỉ 61.6%. Trên ScreenSpot-v2 (dễ hơn) các model chuyên biệt đạt 87–91%. Kết luận: giao coordinate cho LLM đọc thẳng screenshot là rủi ro; **detect trước rồi cho LLM chọn ID an toàn hơn nhiều**.

3. **DETR gốc hội tụ chậm (500 epochs trên COCO)** — không phù hợp hackathon. RT-DETR/RF-DETR đã pretrain sẵn nên chỉ cần fine-tune ~20 epochs là đạt mAP tốt (~0.89 trên custom dataset trong ví dụ Roboflow, ~30 phút trên T4). Đây là lựa chọn tối ưu để giữ "tinh thần DETR" mà vẫn kịp deadline.

4. **AAOS cho phép tự động sinh ground-truth**: `adb exec-out uiautomator dump` trả về XML có thuộc tính `bounds`, `resource-id`, `class`, `content-desc` của mọi element — dùng để auto-label bounding box, tạo dataset COCO mà không cần gán nhãn tay. Đồng thời `adb shell input tap/swipe/text` và `adb exec-out screencap -p` là toàn bộ "tay chân" agent cần.

5. **Verification chéo là điểm khác biệt automotive**: AAOS hỗ trợ `adb shell cmd car_service inject-vhal-event` để bơm tín hiệu xe và kiểm tra ngược UI (ví dụ chỉnh HVAC trên UI → xác nhận signal HVAC trên CAN bus). Đây chính là "cross-vertical bonus" mà đề gợi ý và nền tảng CarSky/VDP của FPT hỗ trợ.

## Details

### A. Bối cảnh cuộc thi và cách bám tiêu chí chấm

FPT Automotive Hackathon 2026 (chủ đề "Shape The AI-Defined Mobility Era") chạy từ 15/6 đến 23/8/2026, tổng giải thưởng 250 triệu đồng, vận hành trên nền tảng ảo hóa CarSky/Virtual Development Platform (VDP) — cho phép phần mềm "tin" là đang chạy trên xe thật, tích hợp gateway, CAN, mô phỏng ECU. Top 5 đội thi coding trực tiếp ngày 22/8 và Demo Day chung kết 23/8 tại Hà Nội.

Bốn output bắt buộc (Execution Log, Final Outcome, Visual State Capture, Summary Report) và ba tiêu chí chấm (element detection accuracy, task completion rate, adaptability/self-healing) phải được ánh xạ trực tiếp vào kiến trúc. Bảng ánh xạ chiến lược:

| Tiêu chí BTC | Thành phần chịu trách nhiệm chính | Cách "ăn điểm" |
|---|---|---|
| Element detection accuracy | **Detection module (DETR/RT-DETR của bạn)** + OCR | Báo cáo mAP, precision/recall trên test set AAOS tự dựng |
| Task completion rate | Planner + Executor + Verifier | Đo step success rate & task completion rate định lượng |
| Adaptability / self-healing | Self-Healing agent + detection robustness | Demo đổi theme/layout, re-detect & re-plan |

### B. Khảo sát State-of-the-art (2024–2026)

- **OmniParser / OmniParser V2 (Microsoft)**: "tokenize" screenshot thành element có cấu trúc. V1 dùng **YOLOv8 fine-tuned** trên **67k ảnh** (bounding box trích từ DOM tree của 100k webpage) + caption model. **V2 vẫn dùng YOLOv8 fine-tuned + Florence-2**, dataset "lớn hơn và sạch hơn", **giảm latency 60%**: theo Microsoft Research, "OmniParser V2 reduces the latency by 60% ... 0.6 seconds per frame on an A100 GPU and 0.8 seconds on a single RTX 4090", và "OmniParser+GPT-4o achieves state-of-the-art average accuracy of 39.6 on ... ScreenSpot Pro ... a substantial improvement on GPT-4o's original score of 0.8." Repo tháng 7/2026 bổ sung thêm tùy chọn YOLOv9-E. → Đây là blueprint sát nhất cho đội bạn, chỉ khác bạn thay YOLO bằng DETR.
- **UI-TARS / UI-TARS-1.5 (ByteDance)**: VLM native hợp nhất perception + reasoning + grounding + memory. UI-TARS-1.5 đạt **61.6% ScreenSpot-Pro** (vượt Claude 27.7%, CUA 23.4% theo blog ByteDance Seed), 91.6% ScreenSpot-v2. Open-source 7B. Có thể dùng làm baseline hoặc backup grounding.
- **UGround (OSU/Orby)** & **OS-Atlas**: grounding model chỉ dùng vision, huấn luyện trên 10M+ / 13M element. UGround-V1-7B, OS-Atlas-7B open-source — dùng được như module thay thế nếu DETR chưa đủ.
- **Ferret-UI / Ferret-UI 2 / Ferret-UI Lite (Apple)**: MLLM chuyên UI mobile với "any resolution" (chia màn hình thành sub-images để phóng to icon nhỏ) — bài học quý cho xử lý icon nhỏ. Ferret-UI Lite 3B đạt 91.6% ScreenSpot-v2.
- **SeeClick, CogAgent, AppAgent, Mobile-Agent, ShowUI, Aria-UI, ScreenAI**: các hướng grounding/agent khác, phần lớn cần huấn luyện VLM lớn — không khả thi trong 3 tuần.
- **Claude Computer Use, OpenAI Operator/CUA**: agent thương mại đọc screenshot trực tiếp; grounding accuracy thấp trên UI phức tạp (GPT-4o chỉ 0.8%, Claude Computer Use 17.1% trên ScreenSpot-Pro) → minh chứng cho việc KHÔNG nên phụ thuộc pure VLM.
- **Benchmark AndroidWorld**: 116 task programmatic trên 20 app Android thật, chấm bằng cách inspect system state qua adb — best agent (M3A) chỉ đạt **30.6% vs human 80.0%** (Rawles et al., ICLR 2025). Đây là mẫu tư duy để tự dựng test case & verification cho AAOS.

**Kết luận kiến trúc**: với đội nhỏ + 3 tuần + phần việc DETR đã cố định, hướng **OmniParser-style (detection-first + LLM)** là tối ưu về công/kết quả.

### C. Chiến lược grounding: so sánh 3 hướng

| Tiêu chí | (a) Pure VLM end-to-end | (b) Detection-first + LLM (OmniParser-style) | (c) Hybrid + UI hierarchy (uiautomator XML) |
|---|---|---|---|
| Accuracy click | Trung bình–thấp trên UI phức tạp | **Cao** (detector chuyên biệt) | Rất cao khi hierarchy đầy đủ |
| Adaptability (UI đổi) | Cao (không phụ thuộc cấu trúc) | **Cao** (detect lại bằng vision) | Thấp (vỡ khi resource-id đổi) |
| Chi phí/Latency | Cao (token ảnh lớn, API đắt) | **Vừa** (~0.6–0.8s detect + 1 call LLM) | Thấp (không cần model nặng) |
| Bám yêu cầu "vision-based" | Có | **Có** | Vi phạm tinh thần vision |
| Công sức 3 tuần | Thấp nhưng khó tin cậy | **Vừa, khớp phần DETR** | Thấp nhưng dễ bị trừ điểm |

**Khuyến nghị**: Lấy (b) làm **xương sống** (đúng "vision-based", tận dụng DETR của bạn, ăn điểm accuracy + adaptability). Dùng (c) chỉ như **oracle để auto-label dataset** và làm **verification/fallback phụ** — KHÔNG dùng hierarchy làm nguồn grounding chính để tránh mất tinh thần vision-based mà BTC yêu cầu. (a) chỉ dùng làm **self-healing fallback cuối** khi detector miss element (gửi screenshot cho Gemini/Claude hỏi vùng cần bấm).

### D. Thiết kế chi tiết từng agent (bám proposal TEX)

**Orchestrator + Event Bus**: điều phối pipeline `Parse → Plan → Execute → Verify → Report`, với 3 nhánh xử lý lỗi: Constraint fallback, Verification retry, Hard failure → Abort. Dùng FastAPI + async, mỗi agent là service/worker, giao tiếp qua event bus (có thể Redis pub/sub hoặc in-process asyncio queue cho gọn).

**1. Parser** — chuẩn hóa test case ngôn ngữ tự nhiên thành cấu trúc: `{goal, steps[], preconditions, expected_outcome}`. Dùng LLM + regex để tách bước; chuẩn hóa động từ về tập action chuẩn {CLICK, SWIPE, INPUT, WAIT, VERIFY}.

**2. Planner** — LLM reasoning dựng execution plan. Prompt design:
- Input: goal + step hiện tại + **structured list các element từ detection module** (element_id, type, text, bbox, center, confidence) + lịch sử action.
- Output JSON schema bắt buộc:
```json
{"thought": "...", "action": "CLICK", "target_element_id": 12,
 "value": null, "expected_state": "HVAC panel opens", "confidence": 0.9}
```
- Kỹ thuật: few-shot 2–3 ví dụ AAOS thật; guardrails deterministic (validate element_id tồn tại, action hợp lệ); grounding bằng cách CHỈ cho LLM chọn trong danh sách element đã detect (Set-of-Marks) → tránh hallucinate tọa độ.

**3. Executor** — deterministic runner qua ADB:
- Click: `adb shell input tap <cx> <cy>` (cx,cy = center của bbox).
- Swipe: `adb shell input swipe x1 y1 x2 y2 <duration_ms>`.
- Input: tap vào field → `adb shell input text "<string>"`.
- Capture: `adb exec-out screencap -p > step_n.png`.
- Xử lý ổn định: chờ UI ổn định (poll screenshot diff hoặc sleep có kiểm soát), timeout mỗi action, retry N lần với backoff, hàng đợi lệnh ADB có ưu tiên (screenshot preempt).

**4. Verifier (Data + Vision)** — xác minh sau mỗi bước:
- **Vision**: so sánh screenshot trước/sau (diff), re-detect để xác nhận element mục tiêu đã đổi trạng thái; OCR bằng **PaddleOCR** (chính xác hơn Tesseract trên UI, đặc biệt text nhỏ/đa ngôn ngữ — PP-OCRv5 dùng detector DBNet + recognizer SVTR, weighted accuracy 80.1% trên benchmark nội bộ 13 hạng mục) để đọc nhãn/giá trị; template matching cho icon toggle on/off.
- **Data/Signal**: verify qua CAN/VHAL — `adb shell cmd car_service inject-vhal-event` (bơm) và đọc ngược signal để xác nhận UI khớp trạng thái xe (ví dụ LeftTemperature = 16.5 sau khi bấm giảm nhiệt). Đây là điểm bonus automotive.
- Trả về confidence + evidence (ảnh, giá trị signal).

**5. Self-Healing** — chiến lược nhiều tầng khi lỗi:
- Tầng 1: element không tìm thấy → hạ confidence threshold, re-detect với ảnh phóng to (multi-scale/crop vùng nghi ngờ — học từ Ferret-UI "any resolution").
- Tầng 2: vẫn miss → fallback OCR + text matching để định vị theo nhãn.
- Tầng 3: fallback pure-VLM (gửi screenshot cho Gemini/Claude hỏi vùng bấm).
- Tầng 4: re-plan (LLM lập lại kế hoạch từ trạng thái hiện tại).
- Ghi lại mọi lần heal vào log để chấm điểm adaptability.

**6. Report generator** — sinh 4 output BTC:
- Step-by-Step Execution Log (JSON + human-readable): mỗi bước có action, element, tọa độ, kết quả, screenshot, timestamp.
- Final Task Outcome: Success/Failed.
- Visual State Capture: screenshots mỗi bước.
- Comprehensive Summary Report: bước thành công/thất bại + root cause + task completion rate (%), confidence score tổng hợp.

### E. Phần chuyên sâu: Icon/UI Element Detection với DETR

**E.1. Chọn biến thể DETR**

| Model | Hội tụ | Small object | Fine-tune dataset nhỏ | Khuyến nghị |
|---|---|---|---|---|
| DETR gốc (resnet-50) | 500 epochs, chậm | Kém (chỉ feature 32x downsample) | Khó | Chỉ nếu muốn "đúng chữ DETR" thuần |
| Deformable DETR | ~50 epochs | Tốt (multi-scale deformable attention, K=4 sampling points) | Khá | Tốt cho icon nhỏ |
| DINO / DAB-DETR / Conditional DETR | 12–50 epochs | Tốt | Khá | Cân nhắc (Conditional DETR nhanh hơn 10× DETR gốc) |
| **RT-DETR (r50vd)** | **~20 epochs fine-tune** | Tốt (self-attention bắt context) | **Dễ, có pretrained HF** | **Lựa chọn chính** |
| RF-DETR (Roboflow, DINOv2) | Fine-tune nhanh | Rất tốt (SOTA COCO/RF100-VL) | **Rất dễ, API gọn** | **Ứng viên hàng đầu 2025–2026** |

**Khuyến nghị**: Dùng **RT-DETR `PekingU/rtdetr_r50vd`** làm baseline chính (có sẵn HuggingFace `RTDetrForObjectDetection`, hội tụ nhanh, giữ tinh thần DETR). Nếu có thời gian, thử **RF-DETR** (DINOv2 backbone, SOTA, mạnh về domain adaptation — rất hợp UI lạ; RF-DETR-N chạy 2.3ms/frame trên T4). Giữ **DETR gốc `facebook/detr-resnet-50`** như một mục "so sánh học thuật" trong báo cáo để thể hiện hiểu biết.

**Trung thực về YOLO**: OmniParser dùng YOLOv8 vì tốc độ + độ chín. Tuy nhiên RT-DETR/RF-DETR đã bắt kịp/vượt YOLO cả tốc độ lẫn accuracy — theo paper CVPR 2024, "RT-DETR-R50 achieves 53.1% AP and 108 FPS", vượt DINO-Deformable-DETR-R50 "by 2.2% AP ... and by about 21 times in FPS"; RF-DETR-2XL đạt 60.1 AP — model real-time đầu tiên vượt 60 AP COCO. Nếu bí thời gian train, YOLOv8/v11 là phương án an toàn — nhưng lựa chọn DETR của bạn hoàn toàn hợp lý và cạnh tranh. Lưu ý DETR-family cũng có lợi thế thực nghiệm cho small object nhờ self-attention bắt long-range context (nhiều nghiên cứu UAV/defect detection cho thấy RT-DETR vượt YOLO trên object vài chục pixel).

**Bằng chứng DETR dùng được cho UI**: đã có **UI-DETR** (HCII 2024, Keio University) — cải tiến Anchor DETR bằng cách inject positional features của GUI component vào object query, đánh giá trên VINS dataset và báo cáo vượt cả YOLO lẫn các Transformer khác (số mAP cụ thể nằm sau paywall). Điều này xác nhận DETR-family khả thi cho GUI detection.

**E.2. Dataset**

Public datasets để pretrain/tham khảo taxonomy:
- **RICO**: theo Deka et al. (ACM UIST 2017), chứa design data từ hơn 9.7k app Android trải 27 category, phơi bày hơn 72k UI screen (bản gốc ghi 66k screen / 3M UI element); bản lọc CLAY 50k+ screenshot, 923k element.
- **VINS**: 2,740 screenshot, format Pascal-VOC, 7 class (Background Image, Icon, Image, Text, Text Button, Page Indicator, Upper Task Bar) — baseline mAP gốc 48.08% (Rico) / 74.15% (VINS); class "Icon" khó nhất (~29–33% AP) → lưu ý khi báo cáo.
- **ScreenSpot / ScreenSpot-v2 / ScreenSpot-Pro**: benchmark grounding (không phải detection thuần nhưng dùng đánh giá).
- Khác: WebUI, Wave-UI, GroundUI, AMEX, AITW, RICO Semantics, OmniParser training data, bộ hợp nhất RICO+WebUI (105k ảnh, 3.3M annotation, 12 class: Button, Text, Image, Icon, Input, Link, Checkbox, Toggle, Toolbar, Navigation, Modal, Tab — YOLO format).

**Tự tạo dataset AAOS (quan trọng nhất)** — pipeline auto-labeling:
1. Script điều hướng AAOS emulator (google trout, AAOS 14) qua nhiều màn hình: Settings, HVAC, Media, Bluetooth, Navigation...
2. Mỗi màn: `adb exec-out screencap -p` (ảnh) + `adb exec-out uiautomator dump /dev/tty` (XML).
3. Parse XML: lấy `bounds` → bbox, `class`/`resource-id`/`content-desc` → gán class label (button, icon, text, checkbox, toggle, slider, input field, tab...).
4. Xuất COCO JSON tự động → có hàng nghìn ảnh gán nhãn trong vài giờ, gần như miễn phí.
5. Augmentation bằng **albumentations** (bbox-safe, khai báo `coord_format` đúng): đổi theme ngày/đêm (brightness/contrast), đổi resolution, đổi ngôn ngữ hệ thống, blur nhẹ, RandomScale — trực tiếp tăng adaptability. Luôn visualize vài mẫu augment trước khi train (lỗi format bbox rất phổ biến và âm thầm).
6. Sửa nhãn/bổ sung edge case bằng **Label Studio / Roboflow / CVAT**. Công cụ `hansalemaos/adbuiautolite` (dump uiautomator → pandas DataFrame) hữu ích để tự động hóa.

Lưu ý: XML đôi khi lệch với screenshot (node ẩn, dynamic) — cần filter node `visible-to-user=true`, bỏ bbox 0-diện tích, dedup overlap.

**E.3. Pipeline huấn luyện RT-DETR (thực tế)**

- Chuẩn bị COCO format; dùng `AutoImageProcessor.from_pretrained("PekingU/rtdetr_r50vd")` và `RTDetrForObjectDetection`.
- Class labels UI: button, icon, text, checkbox, toggle, slider, input_field, tab, image, list_item...
- Hyperparameters khuyến nghị (theo tutorial Roboflow chính thức cho RT-DETR, đạt ~0.89 mAP trên custom dataset):
  - `learning_rate = 5e-5`, `num_train_epochs = 20` (tăng dần để cải thiện), `per_device_train_batch_size = 16` (cần ~11GB VRAM), `warmup_steps = 300`, `max_grad_norm = 0.1`, `weight_decay = 1e-4`, `metric_for_best_model = "eval_map"`, `load_best_model_at_end = True`. Train 20 epochs ~30 phút trên Colab T4.
  - Với DETR gốc (nếu so sánh): theo HuggingFace cookbook, `learning_rate = 1e-5` (RẤT nhạy — 1e-4 có thể cho map50 ~99% trong khi 2e-4/5e-5 lại về ~0), batch 4, weight_decay 1e-4, `fp16=True`, cần nhiều epoch hơn nhiều.
- Xử lý small object: tăng resolution input, dùng multi-scale augmentation, cân nhắc crop-and-zoom vùng dày icon.
- Đánh giá mAP bằng `pycocotools` / `supervision` (confusion matrix để phát hiện class imbalance — nguồn false negative phổ biến).
- Lỗi hay gặp: DETR gốc hội tụ cực chậm (theo review arXiv 2306.04670: 35.3% mAP @50 epochs, 44.9% @500 epochs; nhiều paper CVPR xác nhận cần 500 epochs vs 12 epochs của Faster-RCNN) → chọn RT-DETR; class imbalance (icon ít) → oversample/augment; `num_queries` mặc định 300 đủ cho UI thường (mỗi màn <100 element, DETR performance kém khi số object > num_queries).

**E.4. Từ detection đến click**

1. Post-processing: confidence threshold (RT-DETR không cần NMS nhờ end-to-end set prediction, nhưng vẫn dedup overlap cao).
2. Center point: `cx = x + w/2`, `cy = y + h/2` → tọa độ `adb input tap`.
3. Ghép OCR: chạy PaddleOCR, gán text gần icon nhất (khoảng cách bbox) để tạo nhãn ngữ nghĩa ("icon + text").
4. Interactability classification: phân loại element bấm được vs trang trí.
5. **Set-of-Marks (SoM)**: vẽ số ID lên từng element trên screenshot, đưa ảnh đã đánh dấu + danh sách cho LLM chọn. Theo paper SoM (Microsoft), kỹ thuật này giúp GPT-4V grounding tốt đến mức "GPT-4V with SoM in zero-shot setting outperforms the state-of-the-art fully-finetuned referring expression comprehension and segmentation model on RefCOCOg" — chính là cơ chế OmniParser dùng.
6. API contract detection → Planner/Executor:
```json
{"screen_id":"hvac_main","elements":[
  {"element_id":1,"type":"toggle","bbox":[x,y,w,h],
   "center":[cx,cy],"text":"AC","confidence":0.94,"interactable":true}
]}
```

**E.5. Repo/code tham khảo**
- `microsoft/OmniParser` (blueprint tổng), `microsoft/SoM` (Set-of-Marks).
- HuggingFace: `facebook/detr-resnet-50`, `PekingU/rtdetr_r50vd`, cookbook `fine_tuning_detr_custom_dataset`, docs model_doc/detr & rt-detr.
- `roboflow/rf-detr` (+ Colab notebook, ICLR 2026), blog Roboflow "How to Train RT-DETR on a Custom Dataset with Transformers".
- `google-research/android_world` (mẫu test/verification), `bytedance/UI-TARS` (backup grounding), `osunlp/UGround`, `OS-Atlas` (osatlas.github.io).
- ScreenSpot eval repo (`likaixin2000/ScreenSpot-Pro-GUI-Grounding`).
- `hansalemaos/adbuiautolite` (dump uiautomator → pandas, hữu ích auto-label).

### F. Metrics & Evaluation

**Test cases tự dựng trên AAOS** (khớp triết lý AndroidWorld: chấm qua system state chứ không chỉ UI đổi):
- Mở Settings → Bluetooth → bật/tắt.
- Chỉnh HVAC nhiệt độ trái/phải, fan speed (verify qua VHAL signal).
- Media player: play/pause/next, chọn bài.
- Navigation: nhập địa điểm.
- Multi-step: "Bật AC, đặt 22°C, mở Bluetooth" (đo long-horizon).

**Metrics báo cáo**:
- Detection: **mAP@0.5, mAP@0.5:0.95, precision/recall per-class** (nêu rõ icon là class khó, tham chiếu baseline VINS ~29–33% AP cho icon).
- Grounding: **click accuracy** (tọa độ dự đoán rơi trong bbox ground-truth — chuẩn ScreenSpot).
- Execution: **step success rate**, **task completion rate (%)**, số lần self-heal, latency/bước.

**Demo strategy gây ấn tượng**:
- Live run 1 task multi-step end-to-end với execution log cuộn realtime + screenshots.
- **Self-healing demo**: đổi theme ngày→đêm hoặc dịch chuyển layout giữa chừng, agent vẫn hoàn thành → chứng minh adaptability.
- **Cross-vertical**: bấm UI HVAC → hiển thị signal CAN/VHAL đổi theo (Vehicle Data Gateway) → verification chéo.
- Dashboard số liệu: completion rate, mAP, confidence — trực quan hóa.

### G. Lộ trình 3 tuần (Vòng 2: 21/07–10/08/2026)

**Tuần 1 — Base Pipeline (21–27/07)**
- Dựng skeleton FastAPI + Orchestrator + Event Bus; kết nối ADB tới AAOS 14 (google trout) trên VDP.
- Executor cơ bản (tap/swipe/text/screencap) chạy được.
- **DETR track**: viết script auto-label (screencap + uiautomator dump → COCO); thu 1.000–3.000 ảnh AAOS; train RT-DETR baseline lần đầu.
- Parser + Planner prototype (LLM API: Claude/Gemini/GPT) với plan JSON.
- Milestone: chạy được 1 task đơn giản (mở Settings) end-to-end.

**Tuần 2 — Automation Services (28/07–03/08)**
- Hoàn thiện Verifier (Vision diff + PaddleOCR + VHAL signal check).
- Set-of-Marks integration; API contract detection ↔ Planner ổn định.
- **DETR track**: augmentation (theme/resolution/ngôn ngữ), train lại, đạt mAP mục tiêu; xử lý small icon (multi-scale).
- Mở rộng test cases (HVAC, Media, Bluetooth, multi-step).
- Milestone: task completion rate đo được trên ≥10 test case.

**Tuần 3 — Reporting + Self-Healing + Demo (04–10/08)**
- Self-Healing 4 tầng; Report generator sinh đủ 4 output BTC.
- Polish demo, dashboard metrics, kịch bản self-healing & cross-vertical.
- Viết báo cáo: kiến trúc, mAP, completion rate, so sánh DETR vs RT-DETR vs YOLO.
- Milestone: demo hoàn chỉnh + báo cáo publication-ready.

### H. Rủi ro thường gặp và cách né

| Rủi ro | Tác động | Cách né |
|---|---|---|
| DETR gốc train không hội tụ kịp | Mất điểm accuracy | Dùng RT-DETR/RF-DETR pretrained, ~20 epochs |
| XML lệch screenshot khi auto-label | Nhãn bẩn | Filter visible-to-user, dedup, spot-check bằng Label Studio |
| LLM hallucinate tọa độ | Click sai | Chỉ cho LLM chọn element_id (Set-of-Marks), guardrails validate |
| UI động/animation chưa ổn định | Verify sai | Poll screenshot diff, chờ ổn định + timeout |
| Latency pure-VLM cao/đắt | Chậm demo | Detect local (RT-DETR ~0.6–0.8s) + 1 LLM call/bước |
| Icon nhỏ detect kém | mAP thấp | Tăng resolution, multi-scale, crop-zoom, augment |
| Phụ thuộc quá nhiều hierarchy | Mất tinh thần vision-based | Dùng hierarchy chỉ để label + fallback phụ |
| Emulator/VDP flaky | Mất thời gian debug | Record/replay dump + screenshot để debug offline |

## Recommendations

1. **Ngay tuần 1**: ưu tiên tuyệt đối cho pipeline auto-label AAOS (uiautomator → COCO). Đây là đòn bẩy lớn nhất — có dataset sớm thì mọi thứ khác chạy theo. Benchmark chuyển giai đoạn: đạt ≥1.000 ảnh gán nhãn tự động và RT-DETR baseline có mAP@0.5 > 0.6.
2. **Chốt kiến trúc detection-first + LLM** (OmniParser-style) làm xương sống; KHÔNG sa đà pure VLM. Nếu đến cuối tuần 2 mAP RT-DETR < 0.7 trên icon, kích hoạt phương án B: thêm YOLOv8 song song hoặc dùng UGround/OS-Atlas làm grounding phụ.
3. **Đầu tư self-healing + verification VHAL** ở tuần 3 — đây là hai thứ ăn điểm phân hóa (adaptability + cross-vertical bonus) mà ít đội làm được. Benchmark: demo được ≥1 kịch bản UI thay đổi mà agent tự phục hồi, và ≥1 verification chéo qua CAN signal.
4. **Báo cáo phải định lượng**: luôn kèm mAP, precision/recall per-class, task completion rate %, số lần self-heal. Giám khảo automotive đánh giá cao con số + evidence hơn lời nói.
5. **Trình bày trung thực trade-off DETR vs YOLO** trong báo cáo — thể hiện chiều sâu kỹ thuật, ghi điểm với hội đồng chuyên gia.

## Caveats

- Con số grounding accuracy (ScreenSpot) là của model VLM chuyên biệt trên benchmark public, không phải AAOS/IVI — dùng để định hướng, không phải cam kết kết quả trên UI ô tô.
- Latency OmniParser V2 (0.6–0.8s/frame) đo trên A100/4090; trên VDP/CarSky có thể khác.
- mAP baseline VINS/RICO là của detector cũ (Faster-RCNN/SSD/YOLO), không phải DETR; mAP cụ thể của UI-DETR trên VINS nằm sau paywall nên chưa kiểm chứng được.
- Quy tắc "RT-DETR fine-tune 10–20 epochs" là rule-of-thumb cộng đồng + tutorial Roboflow (20 epochs baseline); kết quả thực tế phụ thuộc dataset của bạn.
- Chi tiết chính xác về format input/output BTC chấm và cấu hình VDP có thể khác tài liệu công khai — luôn ưu tiên tài liệu chính thức BTC cung cấp.
- Chưa xác minh được số ảnh chính xác của dataset detection OmniParser V2 (Microsoft chỉ mô tả định tính "lớn hơn, sạch hơn"; con số 67k là của V1).