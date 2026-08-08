# Kịch bản thuyết trình & Q&A — Vision UI Navigation Agent

Tài liệu "cầm tay" khi pitch. Học theo thứ tự: elevator pitch → storyline →
demo script → số liệu thuộc lòng → Q&A. Kiến thức nền cho từng câu trả lời
nằm trong [vision-handbook.md](vision-handbook.md) (có chỉ mục section).
**Slide trình chiếu sẵn dùng**: mở [presentation/slides.html](presentation/slides.html)
bằng browser (phím mũi tên chuyển slide, Ctrl+P in PDF) — 13 slide bám đúng
storyline dưới đây, nhúng sẵn ảnh evidence thật.

---

## 1. Elevator pitch (30 giây — thuộc lòng)

> "Kiểm thử HMI ô tô hôm nay là viết script tọa độ: UI đổi một pixel, cả bộ
> test vỡ. TEX của chúng tôi thay script bằng một AI agent NHÌN màn hình như
> con người: mô tả test case bằng tiếng Việt, agent tự nhìn — hiểu — bấm —
> và XÁC MINH kết quả xuống tận tín hiệu xe VHAL. Khi giao diện đổi theme hay
> layout, agent tự phục hồi bằng 4 tầng self-healing thay vì fail. Lõi thị
> giác đi đường RT-DETR với toàn bộ hạ tầng tự gán nhãn — train — đánh giá
> nằm sẵn trong repo: ~1.000 ảnh dataset AAOS trong vài phút, không tốn một
> công gán tay nào."

## 2. Storyline slide (10 slide đề xuất)

1. **Nỗi đau**: 3 vấn đề slide BTC (execution chậm, script khó bảo trì,
   remote khó) — mở bằng ảnh script tọa độ vỡ.
2. **Giải pháp**: NL test case → AI làm phần còn lại. Demo GIF 10s ở ngay
   slide này nếu được.
3. **Kiến trúc**: sơ đồ 3 khối (web / AI multi-agent / automation server) —
   đúng slide SYSTEM DESIGN đã nộp, giờ chỉ vào từng khối nói "đã chạy".
4. **Vì sao KHÔNG pure-VLM**: bảng ScreenSpot-Pro (GPT-4o 0.8%...) → nguyên
   tắc "AI suy luận, detector định vị, automation thực thi".
5. **Perception**: RT-DETR + lý do chọn (DETR 500 epochs vs RT-DETR 20;
   53.1 AP/108 FPS) + Set-of-Marks minh họa bằng ảnh SoM thật từ artifacts.
6. **Vũ khí bí mật — auto-labeling**: uiautomator/oracle → COCO, nghìn ảnh
   trong vài phút, augmentation theme/layout nằm sẵn trong dataset.
7. **Verification Data + Vision**: 3 lớp check, nhấn VHAL cross-check (UI nói
   20°, tín hiệu xe xác nhận 20°) — cross-vertical bonus.
8. **Self-healing 4 tầng**: bảng T1–T4 + số liệu run chaos thật (đổi theme
   giữa run: 6/6 bước, 1 bước được T4 cứu).
9. **Số liệu & 4 output BTC**: completion rate, heal count, latency; ảnh
   report.html.
10. **Roadmap & platform vision**: từ AAOS sim → VDP/CarSky → mọi dự án
    Embedded (đúng slide "Tầm nhìn" đã nộp).

## 3. Demo script (5 phút, đã kiểm chứng chạy được)

Chuẩn bị trước (2 terminal + browser, hoặc chạy sẵn):

```powershell
# T1: gateway (simulator)
cd automation-server ; py -3.12 -m uvicorn main:app --port 8002
# T2: orchestrator eager
cd ai-multi-agent ; $env:PYTHONPATH=(Get-Location).Path ; $env:CELERY_EAGER="1"
py -3.12 -m uvicorn orchestrator.app:app --port 8001
# T3: web
cd web ; npm run dev
```

**Cảnh 1 — "Đây là mắt của agent" (45s).** Chạy workflow *Vision Detector
(perception demo)*. Mở `som_image` trong artifacts: mọi nút được đánh số +
box. Câu nói: *"Trước khi bấm bất kỳ đâu, agent tokenize màn hình thành danh
sách element có cấu trúc — đây là Set-of-Marks, cơ chế OmniParser của
Microsoft dùng, thay YOLO của họ bằng RT-DETR của chúng tôi."*

**Cảnh 2 — E2E happy path (90s).** Workflow *Vision UI Navigation (AAOS)*,
gõ vào chat:

> Mo Climate, bat AC, dat nhiet do ghe lai 20 do, sau do mo Settings, bat Bluetooth

DAG sáng dần parse→navigate→report. Mở `report.html`: chỉ vào từng step card
— action, lệnh `input tap x y`, 3 check xanh. Câu chốt: *"Để ý bước nhiệt độ:
agent đọc giá trị hiện tại 22.0, tự tính cần bấm nút trừ 4 lần, và
verification xác nhận CẢ chữ 20.0 trên màn hình LẪN tín hiệu
HVAC_TEMPERATURE_SET ở tầng xe = 20.0."*

**Cảnh 3 — Self-healing (60s, đòn quyết định).** Workflow *Vision
Self-Healing Demo (theme flip)*, gõ:

> Mo Climate, bat AC, dat nhiet do ghe lai 19 do, giam quat 1 nac, mo Media, phat nhac

Câu nói khi chạy: *"Giữa run, hệ thống TỰ đổi giao diện từ ngày sang đêm —
đúng ác mộng làm vỡ script truyền thống. Agent re-detect bằng vision nên
đi tiếp bình thường; ở bước cuối planner chọn nhầm, tầng self-healing T4
re-plan và cứu bước đó — tất cả được ghi trong report, kèm tín hiệu
MEDIA_PLAYING=true xác nhận nhạc thật sự phát."* Mở report chỉ vào banner
"Adaptability event" + heal card màu cam.

**Cảnh 4 — (nếu có thiết bị) máy thật (30s).** `adb devices` →
`DEVICE_BACKEND=adb` → restart gateway → chạy "Mo Settings, bat Bluetooth".
Câu nói: *"Không đổi một dòng code AI — contract /device/* là đường ranh,
VDP/CarSky chỉ là một backend nữa sau contract đó."*

Dự phòng demo hỏng: mở sẵn `report.html` của run đã chạy (artifacts giữ
nguyên) — trình bày trên evidence tĩnh.

## 4. Số liệu thuộc lòng (quote không cần nhìn giấy)

**Benchmark (nguồn public, để bảo vệ kiến trúc):**
- GPT-4o grounding trên ScreenSpot-Pro: **0.8%**; Claude Computer Use:
  **17.1%**; UI-TARS-1.5 (SOTA): **61.6%**; OmniParser+GPT-4o: **39.6**.
- DETR gốc: ~**500 epochs** hội tụ COCO; RT-DETR fine-tune ~**20 epochs**;
  RT-DETR-R50: **53.1 AP / 108 FPS** (CVPR 2024), nhanh hơn
  DINO-Deformable ~21x.
- OmniParser V2: 0.6s/frame trên A100; dataset V1: 67k ảnh từ DOM tree.
- VINS baseline: mAP 74.15%, class Icon khó nhất ~29–33% AP.
- AndroidWorld: agent tốt nhất 30.6% vs người 80% — bài toán này CHƯA giải
  xong trên thế giới, nên kiến trúc phòng thủ nhiều tầng là đúng đắn.

**Của hệ mình (đo thật trên simulator, ngày 26/07/2026):**
- E2E 5 bước tiếng Việt: **5/5, completion 100%**, ~1.2–1.5s/bước, verify
  VHAL khớp cả 3 signal (AC, nhiệt độ, Bluetooth).
- Chaos run đổi theme giữa chừng: **6/6**, 1 bước được self-healing T4 cứu.
- Heuristic detector: fusion 3 cue nâng recall **47% → 74%** (IoU 0.3, GT
  có padding) và **96% theo click-recall** — tái lập bằng
  `python -m vision.tools.tune_heuristic`; đây là FLOOR, RT-DETR là đường
  chính thức.
- Auto-label: 1.000 ảnh COCO trong vài phút, 0 công gán tay.
- **30 unit test** cho lõi quyết định (parser/planner/verifier/ocr/som/heal)
  + review đa chiều bằng multi-agent với verify đối kháng đã chạy trên code.

## 5. Q&A dự kiến (câu hỏi khó + trả lời chuẩn)

**Q: Sao không dùng thẳng GPT-4V/Claude cho cả bài?**
A: Grounding của VLM thuần trên UI thật rất yếu — GPT-4o 0.8% trên
ScreenSpot-Pro. Chúng tôi để LLM làm đúng việc nó giỏi (suy luận, chọn trong
danh sách đánh số) và cấm nó làm việc nó kém (sinh tọa độ). Đây cũng chính là
kết luận của Microsoft khi làm OmniParser.

**Q: Sao chọn DETR mà không phải YOLO như OmniParser?**
A: Ba lý do: (1) RT-DETR hiện đã ngang/hơn YOLO cả tốc độ lẫn accuracy trên
COCO — 53.1 AP/108 FPS, là paper CVPR 2024; (2) end-to-end set prediction
không cần NMS/anchor — ít mảnh ghép thủ công hơn; (3) self-attention toàn
ảnh giúp icon nhỏ nhờ ngữ cảnh xung quanh, có bằng chứng trên GUI (UI-DETR,
HCII 2024). Và nói thẳng: nếu deadline ép, cắm YOLOv8 vào cùng interface là
một ngày làm việc — kiến trúc không khóa vào model.

**Q: DETR nổi tiếng train chậm, 3 tuần sao kịp?**
A: Đó là DETR GỐC (~500 epochs). Chúng tôi dùng RT-DETR pretrained trên
HuggingFace, chỉ fine-tune ~20 epochs (~30 phút Colab T4) trên dataset tự
gán nhãn. Script train + eval nằm sẵn trong repo.

**Q: Dataset đâu ra mà train?**
A: Auto-labeling: accessibility tree (uiautomator trên máy thật, layout
ground-truth trên simulator) đã biết bbox + class mọi element. Script
random-walk UI, tự đổi theme/layout, xuất COCO — nghìn ảnh/vài phút, không
gán tay. Đây là cách OmniParser xây 67k ảnh từ DOM tree, áp cho automotive.

**Q: Không có mạng/hết quota LLM thì demo chết?**
A: Không. Mọi tầng có fallback deterministic: planner rule-based
(Việt/Anh, không dấu), parser rule-based, self-healing T1/T2 thuần local.
LLM là tăng cường, không phải điểm chết đơn. Run demo hôm nay chạy 100%
không cần key.

**Q: Verify kiểu gì mà tin được? UI hiện 20° nhưng xe có thật sự 20°?**
A: Đúng câu hỏi của chúng tôi. Verifier 3 lớp: pixel diff (bắt tap không
ăn), expected text trên màn hình mới, và lớp automotive: đối chiếu VHAL —
"dat nhiet do 20" phải làm HVAC_TEMPERATURE_SET=20.0 ở tầng dữ liệu xe.
UI nói gì, signal xác nhận nấy.

**Q: UI đổi thì sao — resource-id đổi, theme đổi, layout đổi?**
A: Không phụ thuộc resource-id (đó là lý do không đi đường hierarchy).
Grounding bằng vision tại THỜI ĐIỂM thực thi + 4 tầng self-healing. Demo
vừa rồi đổi theme giữa run, 6/6 bước vẫn xong, log ghi rõ bước nào được
heal cứu.

**Q: Accessibility tree các bạn cũng dùng — vậy có còn là vision-based?**
A: Dùng đúng 2 chỗ hợp lệ: auto-label dataset (offline) và fallback cuối
cùng để demo không chết. Đường chính là detector + OCR trên pixel. Mọi
element đều gắn nhãn `source`/`text_source` — log minh bạch lúc nào là
vision, lúc nào là fallback, không giấu.

**Q: Latency mỗi bước bao nhiêu? Có real-time không?**
A: Hiện ~1.2–1.5s/bước trên laptop CPU với heuristic detector (đã gồm
screenshot, detect, verify 2 lần chụp). RT-DETR trên GPU ~0.6–0.8s/frame
theo chuẩn OmniParser V2. Kiểm thử tự động không cần real-time 60fps —
cần ĐÚNG và có bằng chứng.

**Q: Sao không so sánh với Appium/UIAutomator script truyền thống?**
A: Có so: script truyền thống fail khi UI đổi (đó là 1 trong 3 nỗi đau
slide BTC nêu). Điểm khác biệt của chúng tôi không phải "bấm được nút" mà
là: hiểu ngôn ngữ tự nhiên, chịu được UI đổi, và tự sinh report có root
cause — vai trò một test engineer, không phải một script.

**Q: Multi-agent để làm gì, sao không viết 1 script Python?**
A: Ba giá trị: (1) mỗi agent một trách nhiệm rõ (parser/planner/executor/
verifier/healer/report) — đúng kiến trúc TEX đã nộp vòng 1, dễ thay từng
mảnh (thay detector, thay LLM); (2) orchestrator cho phép chạy song song
nhiều session/test case, có human-in-the-loop khi cần duyệt; (3) execution
log per-step tự nhiên rơi ra từ kiến trúc — chính là output BTC đòi.

**Q: Nếu 2 nút giống hệt nhau trên màn hình (2 nút "+")?**
A: Planner không chọn theo nhãn đơn lẻ mà theo ngữ cảnh hình học: nút "+"
CÙNG HÀNG với ô giá trị của đúng bên ghế (driver/passenger) — xem
`_plus_minus_button`. LLM path thì nhận đủ bbox/center của từng element
để phân biệt. Nếu vẫn nhập nhằng → verify fail → self-healing re-plan.

**Q: Điểm yếu lớn nhất hiện tại?**
A: Ba điểm, nói thẳng: (1) checkpoint RT-DETR cần train trên dataset VDP
thật để có con số mAP cuối — hạ tầng đã sẵn, việc còn lại là giờ GPU;
(2) OCR mặc định đang fallback oracle khi chưa cài Paddle — cài là xong;
(3) VHAL trên thiết bị thật mới map 4 property HVAC chuẩn AAOS (simulator thì
phủ đủ cả media/bluetooth/nav); area id theo mask của emulator tham chiếu và
override được bằng env `VHAL_AREA_IDS` — đối chiếu tài liệu VDP khi được cấp.
Roadmap 3 tuần trong solution.md cover cả ba.

**Q: Scale sang dự án khác (cluster, infotainment hãng khác) thế nào?**
A: Đổi 2 thứ: dataset (chạy lại autolabel trên UI mới — vài giờ) và bảng
synonyms/VHAL mapping (file config). Contract /device/*, vòng lặp agent,
report giữ nguyên — đúng tầm nhìn platform "giữ Core, thay tool đặc thù"
đã nộp.

## 6. Điều KHÔNG nên nói / bẫy cần tránh

- Đừng nói "chúng tôi đạt X% mAP" khi chưa chạy train thật — nói "hạ tầng
  đo sẵn sàng, số sẽ có sau khi train trên dataset VDP" + quote số benchmark
  public thay thế.
- Đừng gọi simulator là "AAOS" trần — gọi đúng: "digital twin thu nhỏ phục
  vụ demo + auto-label; đường tích hợp VDP là DEVICE_BACKEND=adb".
- Đừng hứa real-time; hứa ĐÚNG + evidence.
- Nếu bị bắt bẻ số benchmark: các số VLM là trên benchmark public
  (ScreenSpot), không phải trên AAOS — dùng để ĐỊNH HƯỚNG kiến trúc, không
  phải cam kết kết quả trên UI ô tô (caveat này ghi sẵn trong solution.md).
- Khi demo lỗi bất ngờ: mở report.html của run cũ trong artifacts — "đây là
  evidence của run 10 phút trước" — bình tĩnh, hệ được thiết kế evidence-first
  chính vì lý do này.
