# DD-01 — Device Gateway (Detailed Design)

> Một phần của bộ tài liệu thiết kế Vision-Based UI Navigation Agent.
> Kiến trúc tổng thể: [ad.md](ad.md). Danh mục DD: [README.md](README.md).

## 1. Mục đích và phạm vi

Device gateway (`automation-server`, FastAPI, port 8002) là "mắt và tay" vật lý
của agent: cung cấp screenshot, tap/swipe/input_text, oracle elements, tầng tín
hiệu VHAL và các hook chaos (theme/layout) qua REST contract `/device/*`. Đây là
đường ranh tích hợp duy nhất giữa AI side và automation side (ADR-6 trong ad.md):
AI chỉ nói chuyện với thiết bị qua `vision/device.py::DeviceClient`, còn phía sau
contract là simulator built-in (`SimAAOS`), máy thật qua adb (`AdbDevice`), hay
automation server của đội automation trên VDP/CarSky đều không ảnh hưởng code AI.

Phục vụ tiêu chí BTC:

- Tiêu chí 3 (adaptability/self-healing): hook `POST /device/theme` và
  `POST /device/layout` là công tắc chaos để chứng minh agent tự phục hồi.
- Tiêu chí 1 gián tiếp: `GET /device/elements` là oracle ground-truth cho
  auto-labeling (DD-12) và fallback detector cuối cùng (DD-02).
- Cross-verification: `GET/POST /device/vhal` cho Verifier đối chiếu UI với
  tầng tín hiệu xe (ADR-4).
- Bằng chứng: `GET /device/events` trả event log mọi tap/swipe/inject.

KHÔNG làm: không detection, không OCR, không reasoning, không retry logic (các
việc đó thuộc DD-02..DD-08). Cũng không phải wrapper adb tổng quát: chỉ expose
đúng tập thao tác contract cần. Contract cũ `/catalog` + `/invoke` (theo
`contracts/openapi.yaml` chung của TEX) vẫn được giữ song song nhưng không phải
đường chạy của vision agent.

## 2. Vị trí trong kiến trúc

Bên gọi: mọi module AI (executor, verifier, navigator, autolabel) đi qua duy
nhất `DeviceClient` (httpx). Bên bị gọi: instance device duy nhất mà server
front, chọn lúc khởi động bằng env `DEVICE_BACKEND`.

```mermaid
flowchart LR
    VIS[DeviceClient trong vision] -->|HTTP Bearer token| GW[automation-server FastAPI 8002]
    GW -->|backend sim| SIM[SimAAOS in-process Pillow]
    GW -->|backend adb| ADB[AdbDevice goi adb subprocess]
    ADB --> DEV[May Android hoac emulator AAOS]
```

## 3. Thiết kế chi tiết

### 3.1 Cấu trúc code

| File | Hàm / lớp chính | Trách nhiệm |
|---|---|---|
| `automation-server/main.py` | `_require_token`, app `FastAPI(dependencies=...)` | Bearer token auth cho mọi route trừ `/health`; so sánh bằng `hmac.compare_digest` |
| `automation-server/main.py` | chọn `device` theo `DEVICE_BACKEND` | 1 instance `SimAAOS` (mặc định) hoặc `AdbDevice`; cùng duck-typed interface |
| `automation-server/main.py` | các route `/device/*` | Map 1-1 request Pydantic (`TapRequest`, `SwipeRequest`, `TextRequest`, `VhalSetRequest`, `ThemeRequest`, `LayoutRequest`) vào method của device |
| `automation-server/main.py` | `/catalog`, `/invoke`, `/invoke/{id}`, `_execute_real`, `_RUNS` | Contract TEX cũ; 3 tool thật (`hmi_touch`, `screenshot_record`, `can_adapter`) chạy trên device, còn lại dummy echo; store LRU tối đa 500 run |
| `automation-server/simulator.py` | `SimAAOS._layout()` | MỘT nguồn sự thật: danh sách element hiển thị của state hiện tại (5 screen: home, climate, media, nav, settings) |
| `automation-server/simulator.py` | `render()`, `screenshot_b64()`, `elements()` | Vẽ đúng các element của `_layout()` bằng Pillow (headless); oracle trả cùng danh sách đó |
| `automation-server/simulator.py` | `tap()`, `_on_tap()`, `swipe()`, `input_text()` | Hit-test trên chính `_layout()`; mutate state; ghi `event_log` |
| `automation-server/simulator.py` | `vhal_get/set/all`, `_VHAL_RANGES` | Tầng tín hiệu; ép kiểu theo giá trị hiện tại + clamp range khi inject |
| `automation-server/simulator.py` | `set_theme()`, `set_layout()`, `events()`, `reset()` | Hook chaos day/night và default/shifted; event log; reset về mặc định |
| `automation-server/adb_device.py` | `AdbDevice._shell/_exec_out` | Chạy `adb [-s serial] shell/exec-out` qua subprocess, timeout 15/20s |
| `automation-server/adb_device.py` | `screenshot`, `tap`, `swipe`, `input_text`, `elements` | `screencap -p`, `input tap/swipe/text`, `uiautomator dump` parse thành cùng taxonomy element |
| `automation-server/adb_device.py` | `vhal_*`, `VHAL_PROP_IDS`, `set_theme`, `set_layout` | `cmd car_service get/inject` (chỉ build AAOS, best-effort); `cmd uimode night`; layout không hỗ trợ |
| `ai-multi-agent/vision/device.py` | `DeviceClient`, `DeviceError` | Client duy nhất phía AI; httpx + header Bearer; mọi lỗi HTTP gói thành `DeviceError` |
| `ai-multi-agent/vision/device.py` | `wait_settled()` | Poll screenshot đến khi 2 frame liên tiếp gần giống nhau (pixel-diff có dung sai), chặn trên bởi `max_wait_ms` |

### 3.2 Luồng xử lý

Luồng tiêu biểu: một bước CLICK của navigator trên backend sim.

```mermaid
sequenceDiagram
    autonumber
    participant C as DeviceClient
    participant A as FastAPI app
    participant S as SimAAOS
    C->>A: GET device screenshot
    A->>S: screenshot_b64
    S->>S: render tu _layout hien tai
    S-->>C: image_b64 png 1280x800
    C->>A: POST device tap x y kem Bearer token
    A->>A: _require_token kiem tra header
    A->>S: tap x y
    S->>S: hit-test nguoc tren _layout
    S->>S: _on_tap mutate state va vhal
    S->>S: ghi event_log
    S-->>C: ok true hit ac_toggle
    C->>A: GET device vhal prop HVAC_AC_ON
    A->>S: vhal_get
    S-->>C: ok true value true
```

Giải thích: (1-4) screenshot BEFORE render trực tiếp từ `_layout()` của state
hiện tại; (5-6) mọi request qua dependency `_require_token`, sai token trả
401/403 trước khi chạm device; (7-10) `tap` duyệt ngược danh sách `_layout()`
(element vẽ sau thắng), nếu trúng thì `_on_tap` mutate state (đổi screen, toggle
VHAL, tăng giảm nhiệt độ có min/max...) và append `event_log`; (11-13) Verifier
đọc lại VHAL, giá trị đến từ cùng dict state vừa mutate nên UI action và signal
không bao giờ lệch nhau. Trên backend adb, các bước tương ứng là `screencap`,
`input tap`, `cmd car_service get-property-value`.

### 3.3 Quyết định thiết kế đáng chú ý

- **`_layout()` là một nguồn sự thật duy nhất**: `render()` vẽ đúng danh sách
  element đó, `elements()` trả đúng danh sách đó làm oracle, `tap()` hit-test
  trên đúng danh sách đó. Ảnh nhìn thấy, nhãn ground-truth và hành vi không thể
  drift; auto-label vì thế miễn phí và đáng tin (~1000 ảnh COCO trong vài phút).
- **VHAL clamp tại điểm inject, không để vỡ lúc render**: bug thật đã gặp và
  được ghi trong comment `_VHAL_RANGES`: inject `MEDIA_TRACK_INDEX` ngoài range
  sẽ làm `TRACKS[99]` ném IndexError ở MỌI lần render sau đó, tức 500 toàn bộ
  gateway. Cách sửa: `vhal_set` ép kiểu theo kiểu giá trị hiện tại (bool nhận
  cả "true"/"1"/"on") rồi từ chối giá trị ngoài `_VHAL_RANGES` với `ok: false`,
  không raise.
- **Hook chaos là API chứ không phải hack**: `POST /device/theme` đổi palette
  day/night (thực chất set `NIGHT_MODE` trong VHAL, nên dark_mode_toggle trên UI
  và hook chaos là một trạng thái), `POST /device/layout` mode `shifted` đảo thứ
  tự tab bar và dịch content 40px. Layout shift phá script tọa độ cứng nhưng
  không phá vision re-detection, đúng thứ tiêu chí 3 cần chứng minh.
- **Token auth timing-safe, tắt được cho dev**: so sánh bằng
  `hmac.compare_digest`; `AUTOMATION_API_TOKEN` rỗng thì tắt auth kèm log
  warning rõ ràng, bắt buộc set khi orchestrator và gateway khác máy. `/health`
  miễn token để probe được.
- **adb `input_text` từ chối thay vì gõ rác**: `input text` không gõ được
  non-ASCII (tiếng Việt có dấu, emoji) và shell metacharacter bị parse lại phía
  device. Regex `_SAFE_TEXT` chặn trước, trả `ok: false` với error rõ; unicode
  cần IME bridge (ADBKeyBoard), thuộc phần việc đội tích hợp.
- **Bộ nhớ có chặn trên**: `event_log` giữ tối đa 500 entry (cắt 100 khi tràn) ở
  cả hai backend; store `/invoke` là OrderedDict LRU tối đa 500 run. Gateway
  sống lâu không phình RAM.

## 4. Interface

### 4.1 Input / Output

Contract `/device/*` (nguồn: docstring `main.py` + code route, đúng những gì
`DeviceClient` gọi):

| Route | Request | Response |
|---|---|---|
| `GET /device/state` | - | `{backend, width, height, theme, ...}` (sim thêm `screen`, `layout`; adb thêm `serial`) |
| `GET /device/screenshot` | - | `{image_b64, width, height, format: "png", ts}` |
| `POST /device/tap` | `{x: int, y: int}` | sim: `{ok, hit: id hoặc null}`; adb: `{ok}` |
| `POST /device/swipe` | `{x1, y1, x2, y2, duration_ms=300}` | sim: `{ok, action}`; adb: `{ok}` |
| `POST /device/text` | `{text: str}` | `{ok}` hoặc `{ok: false, error}` |
| `GET /device/elements` | - | `{elements: [{id, type, text, bbox: [x,y,w,h], state?}]}` |
| `GET /device/vhal` | query `prop`, `area?` | `{ok, prop, area, value}` |
| `GET /device/vhal/all` | - | `{ok, vhal: {key: value}}` |
| `POST /device/vhal` | `{prop, value, area?}` | `{ok, ...}` hoặc `{ok: false, error}` |
| `POST /device/theme` | `{theme: "day"\|"night"}` | `{ok, theme}`; sai giá trị: 400 |
| `POST /device/layout` | `{mode: "default"\|"shifted"}` | `{ok, layout}`; adb hoặc mode sai: 400 |
| `POST /device/reset` | - | `{ok}` |
| `GET /device/events` | query `limit=50` | `{events: [{ts, source, event, detail}]}` |

Taxonomy `type` của element (dùng chung với detector DD-02): `button`, `toggle`,
`text`, `input`, `list_item`, `tab`, `icon` (adb thêm `slider` từ SeekBar).

Chữ ký client phía AI (`vision/device.py`):

```python
class DeviceClient:
    def __init__(self, base_url: str | None = None, timeout: float = 20.0) -> None
    def state(self) -> dict[str, Any]
    def screenshot(self) -> Image.Image          # decode b64 -> PIL RGB
    def elements(self) -> list[dict[str, Any]]   # oracle, KHONG phai vision path
    def tap(self, x: int, y: int) -> dict[str, Any]
    def swipe(self, x1, y1, x2, y2, duration_ms: int = 300) -> dict[str, Any]
    def input_text(self, text: str) -> dict[str, Any]
    def vhal_get(self, prop: str, area: str | None = None) -> dict[str, Any]
    def vhal_all(self) -> dict[str, Any]
    def vhal_set(self, prop: str, value: Any, area: str | None = None) -> dict[str, Any]
    def set_theme(self, theme: str) -> dict[str, Any]
    def set_layout(self, mode: str) -> dict[str, Any]
    def reset(self) -> dict[str, Any]
    def wait_settled(self, settle_ms: int, max_wait_ms: int = 2000) -> None
```

### 4.2 Cấu hình

| Biến | Phía | Mặc định | Ý nghĩa |
|---|---|---|---|
| `AUTOMATION_API_TOKEN` | gateway + AI | rỗng | Shared-secret Bearer; rỗng = tắt auth (chỉ dev); phải khớp hai phía |
| `DEVICE_BACKEND` | gateway | `sim` | `sim` = SimAAOS built-in; `adb` = máy thật/emulator |
| `ADB_SERIAL` | gateway | rỗng | Chọn device khi cắm nhiều máy (adb -s) |
| `ADB_PATH` | gateway | `adb` | Đường dẫn binary adb |
| `AUTOMATION_SERVER_URL` | AI (`shared/config`) | - | Base URL gateway; đổi môi trường = đổi biến này, zero code change |
| `timeout` (param `DeviceClient`) | AI | 20.0s | Timeout httpx mỗi request |
| `settle_ms`, `max_wait_ms` (param `wait_settled`) | AI per-step | -, 2000 | Nhịp poll và chặn trên chờ UI ổn định |

## 5. Xử lý lỗi và fallback

| Tình huống | Hành vi (theo code) |
|---|---|
| Thiếu header Bearer khi auth bật | 401 `missing bearer token` |
| Token sai | 403 `invalid token` (`hmac.compare_digest`) |
| `AUTOMATION_API_TOKEN` rỗng | Auth tắt, log warning "dev only" lúc khởi động |
| Tap trượt mọi element (sim) | Không lỗi: `{ok: true, hit: null}`, bỏ focus input, log `tap_miss`; planner/healer phía trên tự xử lý |
| `input_text` khi không có ô focus (sim) | `{ok: false, error: "no focused input field"}`, log `input_text_dropped` |
| `input_text` chứa non-ASCII/metachar (adb) | `{ok: false, error: ...}` trước khi chạm device, log `input_text_rejected` |
| VHAL prop không tồn tại | `{ok: false, error: "unknown property ..."}` |
| VHAL value sai kiểu | `{ok: false, error: "invalid value ..."}` (ép kiểu theo giá trị hiện tại thất bại) |
| VHAL value ngoài `_VHAL_RANGES` | `{ok: false, error: "... out of range ..."}`, state giữ nguyên (tránh IndexError khi render) |
| `car_service` không có (phone, non-AAOS) | adb `vhal_get/set` bắt RuntimeError, trả `{ok: false, error: "car_service unavailable"}`; run không chết, Verifier bỏ qua check tín hiệu |
| `theme` ngoài day/night | 400 tại route |
| `layout` trên adb hoặc mode sai | Device trả `ok: false`, route đổi thành 400 `layout shift is a simulator-only demo hook` |
| adb shell/exec-out exit khác 0 | RuntimeError kèm stderr; nổi lên thành HTTP 500 phía gateway |
| `uiautomator dump` trả XML hỏng | RuntimeError `uiautomator dump unparseable` sau khi đã cắt phần rác quanh XML |
| Gateway unreachable / HTTP error (phía AI) | `DeviceClient` gói mọi `httpx.HTTPError` thành `DeviceError`, surfaced vào run log |
| UI không bao giờ ổn định (clock nhấp nháy) | `wait_settled` dùng pixel-diff có dung sai (>12 mức xám, <0.1% pixel) thay vì so byte, và luôn thoát tại `max_wait_ms` |
| `/invoke` tool thật ném exception (thiếu field, coords sai) | Bắt lại thành `result: {ok: false, error}` thay vì 500 |
| `/invoke` unitId lạ, `/invoke/{id}` runId lạ | 404 |

## 6. Kiểm thử và bằng chứng

- `automation-server/tests/test_gateway.py` (17 test, pass toàn bộ) kiểm trực
  tiếp gateway: hit-test tâm mọi element (render/oracle/hit-test không lệch),
  toggle-VHAL hai chiều, clamp inject, theme/layout hook, reset, parse
  uiautomator canned XML, encode_input_text quoting, regex VHAL đa phiên bản,
  repair PNG CRLF. `ai-multi-agent/tests/test_vision_core.py` (30 test) cover
  lõi AI side. Gateway còn được kiểm bằng E2E: simulator chính là
  môi trường mọi số liệu dưới đây chạy trên đó.
- E2E 5 bước tiếng Việt (26/07/2026, simulator, laptop CPU): 5/5 = 100%
  completion, ~1.3-1.5s/bước; verify chéo VHAL khớp cho AC, nhiệt độ, Bluetooth,
  chứng minh đường "UI action -> signal changed" của `_on_tap` + `vhal_get`.
- Chaos run đổi theme giữa chừng qua `POST /device/theme`: 6/6 bước thành công,
  1 bước được self-healing T4 cứu; hook chaos hoạt động đúng vai trò trigger
  adaptability.
- Auto-label qua `GET /device/elements`: ~1000 ảnh COCO trong vài phút, dựa
  trên bất biến render = oracle của `_layout()`.

## 7. Giới hạn và hướng mở rộng

- SimAAOS là render Pillow tĩnh, deterministic: không animation, không latency
  thật, không keyboard overlay; hành vi swipe chỉ có scroll list media. Số đo
  trên sim là lower bound độ khó so với HMI thật.
- Backend adb: `tap` không trả `hit` (không hit-test được, chỉ Verifier xác
  nhận sau); `input_text` chỉ ASCII an toàn, tiếng Việt có dấu cần IME bridge
  (ADBKeyBoard) chưa tích hợp; VHAL mới map 4 property HVAC và chỉ chạy trên
  build AAOS; `set_layout` không hỗ trợ (hook chỉ có trên sim).
- `elements()` trên adb phụ thuộc `uiautomator dump` (chậm, có thể fail trên
  app vẽ custom); đúng thiết kế thì nó chỉ là oracle auto-label/dev fallback,
  không phải vision path.
- Gateway giữ đúng 1 device instance mỗi process; muốn nhiều device song song
  phải chạy nhiều instance server (chấp nhận được cho hackathon).
- Bước tiếp theo: đội automation implement cùng contract `/device/*` trên
  VDP/CarSky (AI side chỉ đổi `AUTOMATION_SERVER_URL`); bổ sung IME bridge cho
  input tiếng Việt trên máy thật; mở rộng `VHAL_PROP_IDS` theo property id đo
  được trên bench thật.
