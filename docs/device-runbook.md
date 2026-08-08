# Device Runbook — chạy Vision Agent trên thiết bị Android thật / Head Unit

Checklist vận hành khi rời simulator: điện thoại Android, emulator AAOS,
hoặc Head Unit (HU) trên VDP/CarSky. Nguyên tắc: **AI side không đổi một dòng
nào** — chỉ gateway đổi backend.

## 1. Chuẩn bị thiết bị (một lần)

| Bước | Điện thoại | AAOS emulator / HU |
|---|---|---|
| Bật Developer options | Settings > About > gõ 7 lần Build number | thường bật sẵn |
| Bật USB debugging | Developer options > USB debugging | `adb connect <ip>:5555` nếu qua mạng |
| Cài platform-tools | [developer.android.com/tools](https://developer.android.com/tools/releases/platform-tools) — thêm `adb` vào PATH hoặc đặt `ADB_PATH` | như nhau |
| Chấp nhận RSA dialog | cắm cáp, chọn "Always allow" trên máy | như nhau |

## 2. Preflight — BẮT BUỘC trước mọi demo

```powershell
cd automation-server
py -3.12 preflight.py                # hoặc --serial <id> nếu nhiều máy
```

Preflight chạy đúng chuỗi lệnh agent sẽ dùng (devices → wake → info →
screenshot → uiautomator → input → VHAL) và in bảng PASS/FAIL kèm gợi ý sửa.
`VHAL` là INFO: điện thoại không có `car_service` là bình thường — verifier
tự bỏ qua check tín hiệu khi gateway không trả lời được (không fail oan).

## 3. Chạy gateway với backend adb

```powershell
cd automation-server
$env:DEVICE_BACKEND = "adb"          # + $env:ADB_SERIAL nếu nhiều máy
py -3.12 -m uvicorn main:app --port 8002
```

Kiểm tra nhanh: `curl http://localhost:8002/device/state` phải trả model +
kích thước màn thật. Từ đây web/orchestrator dùng y hệt như với simulator.

## 4. Test case khuyến nghị theo loại thiết bị

| Thiết bị | Test case gõ vào chat | Lưu ý |
|---|---|---|
| Điện thoại | "Mo Settings, bat Bluetooth" | text tiếng Anh trên UI thật; verify bằng vision diff + text (VHAL tự skip) |
| Điện thoại | "Mo Settings, tat Wi-Fi, bat lai Wi-Fi" | toggle state đọc từ uiautomator `checked` |
| AAOS emulator | "Mo Climate, bat AC, dat nhiet do 20 do" | có `car_service`: verify chéo VHAL chạy đủ 3 lớp |
| HU trên VDP | theo tài liệu test case BTC | đối chiếu VHAL property id với tài liệu VDP trước (xem 6) |

Khuyến nghị cấu hình bước navigate khi chạy máy thật lần đầu:
`detector=auto` (heuristic + oracle uiautomator), `verify=full`,
`settle_ms=500` (máy thật chậm hơn sim), `max_steps` đủ lớn.

## 5. Điều đã xử lý sẵn cho máy thật (không cần lo)

- **Screenshot hỏng kiểu CRLF**: gateway validate PNG magic, tự sửa mangling
  và fallback chụp vào `/sdcard` rồi đọc lại (`adb_device.screenshot`).
- **`uiautomator dump /dev/tty` bị từ chối** trên một số build: fallback dump
  file mặc định + `cat` + dọn file.
- **Màn khóa/tắt**: `reset` = WAKEUP + `wm dismiss-keyguard` + HOME.
- **`wm size` Override**: dùng kích thước override (đúng hệ tọa độ input)
  thay vì physical.
- **Text tiếng Việt/emoji**: `input text` của Android không gõ được non-ASCII
  — gateway trả `ok:false` với thông báo rõ thay vì gõ rác; executor ghi
  `device_rejected` vào log. Cần gõ unicode thật: tích hợp IME bridge
  (ADBKeyBoard) — việc của automation team.

## 6. Tích hợp VDP/CarSky (đội automation)

Hai lựa chọn, chọn một:

1. **Dùng luôn backend adb** của gateway này trỏ vào HU (`adb connect`), đối
   chiếu và bổ sung `VHAL_PROP_IDS` trong `adb_device.py` theo tài liệu VDP
   (hiện phủ 4 property HVAC chuẩn AAOS; `inject-vhal-event` cú pháp có thể
   khác giữa các build — kiểm chứng bằng `adb shell cmd car_service -h`).
2. **Tự implement contract `/device/*`** (danh sách route trong docstring
   `automation-server/main.py`) trên nền tảng automation riêng của đội — AI
   side chỉ cần đổi `AUTOMATION_SERVER_URL`.

## 7. Troubleshooting

| Triệu chứng | Nguyên nhân thường gặp | Sửa |
|---|---|---|
| `adb devices` trống | cáp chỉ sạc / chưa bật USB debugging | đổi cáp data, bật lại debugging |
| `unauthorized` | chưa chấp nhận RSA | mở khóa máy, chọn Always allow |
| screenshot FAIL trong preflight | policy chặn screencap (một số HU) | thử `adb shell screencap -p /sdcard/x.png` tay; nếu vẫn chặn cần quyền từ image |
| uiautomator FAIL | app accessibility khác đang giữ service | tắt các tool automation khác; fallback file đã tự chạy |
| elements = 0 trên màn hình có nội dung | app vẽ bằng game engine/WebView không expose tree | vẫn chạy được bằng heuristic detector + OCR (cài `.[cv]` + `.[paddle]`); oracle chỉ là fallback |
| Bước nào cũng chậm | settle poll chờ animation | tăng `settle_ms` lên 500-800, tắt animation trong Developer options |
| VHAL luôn skip trên AAOS | property id khác image | cập nhật `VHAL_PROP_IDS` theo tài liệu build |

## 8. Định nghĩa "chạy tốt trên thiết bị" để báo cáo

Ghi lại cho slide/BTC sau khi chạy máy thật: preflight PASS toàn bộ; 1 test
case E2E hoàn thành với report.html; completion rate + số heal; latency/bước
(kỳ vọng 2-4s trên máy thật do screencap ~300-700ms); ảnh SoM chụp từ UI thật.
