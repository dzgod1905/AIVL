# Báo Cáo Kỹ Thuật & Tóm Tắt Năng Lực Core Hệ Thống (Gửi Ban Tổ Chức)

Tài liệu này tổng hợp chi tiết toàn bộ luồng hoạt động (Core Flow), bộ kỹ thuật phân tích dữ liệu đầu vào (Excel/Text), và cách thức phối hợp giữa các Đặc vụ Ký sinh AI (Multi-Agent Architecture) trong việc tự động hóa kiểm thử trên thiết bị phần cứng thật thông qua giao diện **Vision UI Navigation (AAOS/Android)**.

---

## 🌟 1. Video Demo & Bằng Chứng Tự Động Hóa Thực Tế

Hệ thống được thiết kế để kiểm thử tự động trực tiếp trên điện thoại/màn hình cảm ứng (không dùng mock), cho phép người dùng import file Excel chứa bộ kịch bản kiểm thử đa luồng (**Test Suite V2**) hoặc điều khiển trực tiếp qua natural language (chat).

### Video Báo cáo Demo Chạy Bộ Test Suite V2
![Demo Test Suite Execution](./demo_media/demo_suite_v2_16h07.webp)
> *Video minh chứng (quay thực tế lúc 16:15): Import file kịch bản QA `test_suite_v2.xlsx` từ máy tính -> Hệ thống nạp 2 Testcases -> Chạy tuần tự thực tế trên màn hình thiết bị (Live Device View) -> Các Agent phối hợp điều khiển & chẩn đoán lỗi -> Kết xuất Báo cáo tự động hóa chi tiết.*
> *📦 **Tệp video định dạng MP4 chất lượng cao (3.4 MB) đính kèm gửi BTC**: [demo_suite_v2_16h07.mp4](./demo_media/demo_suite_v2_16h07.mp4)*

### Minh Chứng Thị Giác Máy Tính (Set-of-Marks - SoM & Verification)
![SoM Detection & Step Report](./demo_media/report_16h07_step1.png)
> *Báo cáo kiểm thử tự động (kết xuất thực tế lúc 16:07) thể hiện 3 góc nhìn cho mỗi bước thi hành: Màn hình trước (Before), Màn hình nhìn dưới góc mắt của AI (Set-of-Marks: Các bounding box đỏ cùng nhãn ID được tự động gán cho từng phần tử UI), và Màn hình sau khi thi hành lệnh (After) kèm độ trượt pixel & OCR chẩn đoán trạng thái thành công.*

---

## 🔬 2. Cơ Chế Làm Sạch Câu Lệnh & Đồng Bộ Parser (Cải Tiến Kỹ Thuật Mới)

Một vấn đề phổ biến khi nạp các bộ Testcase từ các nguồn khác nhau (Excel QA vs Chat tự do) là **sự ô nhiễm từ khóa chỉ dẫn (Instruction Contamination)** bởi các ký tự đánh số thứ tự (ví dụ: `"1. Mở Cài đặt"`, `"3. Tắt Bluetooth"`).

Hệ thống Core đã được trang bị cơ chế chuẩn hóa động trong module `parser_nl.py`:
- **Thanh lọc biểu thức tuần tự (`_BULLET_PATTERN`)**: Khi parser tiến hành bóc tách ô dữ liệu từ file Excel, bộ lọc tự động rà quét và tách bỏ hoàn toàn các dạng đánh số đầu dòng (ví dụ: `1.`, `2.`, `-`, `*`, `•`) trong cả cột **Steps** và **Expected Results**.
- **Đảm bảo tính trong suốt cho AI Planner**: Nhờ sự tối ưu này, khi một kịch bản phức tạp từ Excel được nạp vào, lệnh chuyển sang cho AI Planner hoàn toàn tinh rọi và sắc nét (ví dụ: `"Tắt Bluetooth"`). Điều này giúp bộ nhận thức của Planner nhận diện chính xác intent là một hành động **TOGGLE** (thay vì nhầm lẫn thành cú click thông thường vào text có chữ số), bảo đảm độ bền vững (robustness) và chính xác tuyệt đối trong môi trường sản xuất.

---

## 🧠 3. Kiến Trúc Sâu Hệ Thống Multi-Agent (Core Flow Deep-Dive)

Để Hội đồng Giám khảo / Ban Tổ Chức (BTC) có cái nhìn tường minh nhất về năng lực công nghệ lõi, phần này mổ xẻ trọn vẹn kiến trúc chu trình DAG (Directed Acyclic Graph) và chuỗi dây chuyền giao tiếp giữa các Sub-agents.

### A. Tổng Quan Kiến Trúc Điều Phối (Macro Flow)
Khi người dùng phát lệnh chạy kiểm thử, dữ liệu đi qua 3 nút (nodes) chính:

```mermaid
graph TD
    A[Raw Input: Excel Suite / Chat Text] --> B[Node: tc_parser<br/>Parser Agent & Normalizer]
    B -->|Plan Document JSON| C[Node: ui_navigator<br/>Core Multi-Agent Orchestrator]
    C <-->|ADB / Scrcpy Commands & Screencap| D[(Thiết Bị Vật Lý Real Device)]
    C -->|Execution Logs & SoM Artifacts| E[Node: report_generator<br/>Report Agent Export]
```

1. **Node `tc_parser` (Parser Agent)**: Chịu trách nhiệm phân tích văn bản thô hoặc file bảng tính Excel, thanh lọc ký tự nhãm, bóc tách cấu trúc tiền điều kiện (Preconditions) và đóng gói thành một **Plan Document** (bản thiết kế thực thi chuẩn hóa JSON).
2. **Node `ui_navigator` (Navigator Node)**: Trái tim điều phối lõi. Nhận Plan Document và quản lý nhóm **5 Sub-agents chuyên biệt** nhằm đóng vai trò một "người dùng kiểm thử ảo" thao tác với điện thoại qua cổng giao tiếp ADB (Android Debug Bridge).
3. **Node `report_generator` (Report Agent)**: Gặt hái toàn bộ hình ảnh minh chứng thi hành, telemetry, độ biến đổi ảnh và xuất bản báo cáo HTML/Markdown tương tác phục vụ kiểm nghiệm QA.

---

### B. Chuỗi Dây Chuyền 5 Sub-Agents trong `ui_navigator` (Micro Flow)

Tại mỗi bước (step) của kịch bản, bộ 5 Sub-agent vận hành xoay vòng theo mô hình một chuỗi đóng gói (Feedback Loop):

```mermaid
flowchart LR
    P[👁️ Perceiver<br/>SoM & OCR] -->|Elements + SoM Image| PL[🧠 Planner<br/>Vision LLM / Intent]
    PL -->|PlanAction JSON| EX[⚙️ Executor<br/>ADB Shell Commands]
    EX -->|Action Confirmed| V[🕵️‍♂️ Verifier<br/>Pixel Delta & OCR Check]
    V -->|Pass| NEXT[Bước Tiếp Theo]
    V -->|Fail / Obstacle| H[💊 Healer<br/>Self-Healing Strategy]
    H -->|Recovery Attempted| P
```

#### 👁️ 1. Perceiver (Agent Nhận Thức Thị Giác)
- **Nhiệm vụ**: Đọc hiểu và số hóa bức tranh thị giác của thiết bị thật tại thời gian thực.
- **Input**: Ảnh chụp màn hình vật lý (Screenshot PNG) mới nhất trích xuất qua ADB gateway.
- **Xử lý**: 
  - Sử dụng các thuật toán nhận dạng (Object Detection) và đọc chữ bằng quang học (OCR) để vẽ bounding boxes quanh mọi nút bấm, biểu tượng, và các chuỗi text.
  - Sinh ra ảnh bản cờ **Set-of-Marks (SoM)**: Gán nhãn số ID (0, 1, 2...) lên từng thực thể trực tiếp trên ảnh.
- **Output**: Một tập dữ liệu `elements` (chứa tọa độ X/Y, label, bounding box, trạng thái toggle) cùng bức ảnh SoM độ phân giải cao để chuyển tiếp cho trí tuệ trung tâm.

#### 🧠 2. Planner (Agent Lên Kế Hoạch & Suy Luận Intent)
- **Nhiệm vụ**: Phân tích ý định kiểm thử và ra quyết định thao tác thông minh vào thành phần UI nào trên màn hình.
- **Input**: Lệnh kiểm thử (đã làm sạch bởi Parser, vd: *"Tắt Bluetooth"*), Ảnh SoM từ Perceiver, và Ngữ cảnh (History/Preconditions).
- **Xử lý**:
  - Tích hợp động cơ **Vision LLM (như GPT-4V / Claude / LLM Reasoning)**. Agent sẽ kết nối ý niệm semantica giữa lời văn của QA với các hình ảnh nút bấm hiển thị.
  - Nhận định chính xác kiểu hành động: Khi lệnh có động từ mở/tắt (Toggle), Planner không chỉ bấm mà tự động xác minh xem nút công tắc hiện tại đang là trạng thái *Bật* hay *Tắt* trước khi phát ngòi.
- **Output**: Một đối tượng hành động hóa cụ thể `PlanAction` (ví dụ: `{"action": "CLICK", "target_element_id": 9, "confidence": 0.85}`).

#### ⚙️ 3. Executor (Agent Thực Thi Lệnh Vật Lý)
- **Nhiệm vụ**: Biến ý định logic của Planner thành các tác động cơ học trực tiếp trên phần cứng máy.
- **Input**: `PlanAction` từ Planner và từ điển tọa độ tuyệt đối từ Perceiver.
- **Xử lý**: 
  - Quy đổi mã chỉ thị (như `CLICK element 9`) thành tọa độ thực trên độ phân giải màn hình (ví dụ: `x=400, y=251`).
  - Truyền phát tín hiệu đến thợ săn ADB: `input tap 400 251` hoặc `input swipe ...`.
  - *Tính năng làm sạch thiết bị ngầm (Implicit State Reset)*: Có khả năng nhúng các lệnh đặc quyền vô hình giữa các testcase như `@ADB: pm clear com.android.settings` để giải phóng bộ nhớ đệm, đưa máy về màn hình ban đầu mà không làm nhiễu báo cáo test của người quản lý.
- **Output**: Mã phản hồi hệ điều hành (Return code) & trạng thái ghi nhận lệnh.

#### 🕵️‍♂️ 4. Verifier (Agent Thẩm Định & Kiểm Chứng Kết Quả)
- **Nhiệm vụ**: Làm nhiệm vụ như một Kỹ sư Kiểm thử (QA) kỹ tính — kiểm tra chéo xem hành động vừa thực thi có tạo ra thay đổi đúng như kỳ vọng trong Testcase hay không.
- **Input**: Chuỗi kết quả mong đợi (Expected Result, vd: *"Màn hình Bluetooth hiện ra"*), cùng ảnh chụp màn hình thiết bị ngay **Sau (After)** khi thi hành lệnh.
- **Xử lý**: 
  - Tính toán độ chêch lệch pixel trước và sau khi chạm (`ui_changed` delta percentage).
  - Quét OCR đối chiếu chữ đích trên màn hình mới có trùng khớp với `expected_text` hoặc `expected_result` hay không.
- **Output**: Trạng thái **SUCCESS** (cho phép luồng chạy sang bước tiếp theo) hoặc **FAILED** (kích hoạt còi báo nguy để gọi Healer cứu trợ).

#### 💊 5. Healer (Agent Tự Phục Hồi & Thích Ứng - Self-Healing)
- **Nhiệm vụ**: Nét đột phá công nghệ giúp AI không "lìa đời" khi gặp tình huống gay cấn vô định trên máy thật (chẳng hạn quảng cáo chen ngang, pop-up quyền hạn đột ngột giăng ra, hay nút bấm bị cuộn khuất khỏi tầm mắt).
- **Input**: Báo cáo lỗi chi tiết từ Verifier, ảnh hiện trạng màn hình, và chỉ thị gốc.
- **Xử lý**: 
  - Suy luận chiến lược tự chữa lành (Self-Healing Strategy) thông qua cơ chế phân tầng (Tiers 1, 2, 3): Thử quất nút Back/Cancel để xóa rào cản pop-up, thử thực hiện hành động cuộn (Scroll) màn hình xuống để kéo phần tử ẩn lên, hoặc yêu cầu Perceiver chụp lại sau 2 giây (đối phó với hiệu ứng hoạt hình chậm).
  - Khi Healer ra đòn xong, chu trình không báo lỗi vội mà tự động quay trở lại nhánh Perceiver để tiếp diễn vòng chạy.
- **Output**: Lệnh cứu vớt thành công (Healed) hoặc dừng kịch bản một cách có liêm sỉ (Aborted với Diagnostic Trace rõ ràng).

---

## 📊 4. Tóm Tắt Năng Lực & Chỉ Số Đột Phá Cho BTC

| Chỉ Tiêu Kỹ Thuật | Năng Lực Của Hệ Thống AI | Giá Trị Mang Lại Trong Thực Tế |
| :--- | :--- | :--- |
| **Mức Độ Tự Động Hóa** | **100% End-to-End Autonomous** | Không cần viết code test script hard-code kiểu cũ (như Appium/Selenium cứng nhắc), chỉ cần ngôn ngữ tự nhiên hoặc Excel. |
| **Khả Năng Kháng Lỗi (Resilience)** | **Tích Hợp Self-Healing AI** | Khắc phục điểm yếu lớn nhất của Automation QA truyền thống (script hỏng khi đổi nhẹ vị trí nút hay gặp thông báo lạ). |
| **Giao Tiếp Vật Lý Real-time** | **Scrcpy / ADB Low-Latency Mirroring** | Nhìn và điều khiển máy thật ngay tức thì, mô phỏng 100% trải nghiệm của người dùng thực tế trên thiết bị haptics. |
| **Khả Năng Thuyết Trình & Minh Chứng** | **Báo cáo Set-of-Marks (SoM) Visual Evidence** | Giúp Kỹ sư hoặc BTC lập tức quan sát được quy trình tư duy của AI: AI nhìn thấy những nút nào, định vị ra sao và độ thay đổi ảnh sau mỗi lần click. |

---