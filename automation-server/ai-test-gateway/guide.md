# 🚀 AI Test Execution Gateway — Build & Deploy Guide

## Mục lục
1. [Cấu trúc dự án](#1-cấu-trúc-dự-án)
2. [Chạy Local (Development)](#2-chạy-local-development)
3. [Build Docker Image](#3-build-docker-image)
4. [Deploy lên CarSky Platform](#4-deploy-lên-carsky-platform)
5. [Test API Endpoints](#5-test-api-endpoints)
6. [Troubleshooting](#6-troubleshooting)

---

## 1. Cấu trúc dự án

```
ai-test-gateway/
├── main.py              ← FastAPI server (7 API endpoints + health check)
├── requirements.txt     ← Python dependencies
├── Dockerfile           ← Container build (python:3.11-slim + adb)
└── blueprint_node.json  ← CarSky node configuration
```

| File | Vai trò |
|---|---|
| [main.py](file:///d:/hackathon/ai-test-gateway/main.py) | Toàn bộ logic: KUKSA gRPC client, ADB controller, 7 REST endpoints |
| [requirements.txt](file:///d:/hackathon/ai-test-gateway/requirements.txt) | `fastapi`, `uvicorn`, `pydantic`, `pure-python-adb`, `kuksa-client` |
| [Dockerfile](file:///d:/hackathon/ai-test-gateway/Dockerfile) | Image Linux, cài `android-tools-adb`, chạy `adb start-server` → `uvicorn` |
| [blueprint_node.json](file:///d:/hackathon/ai-test-gateway/blueprint_node.json) | Khai báo container node cho CarSky Room Blueprint |

---

## 2. Chạy Local (Development)

### Yêu cầu
- Python 3.11+ đã cài trên máy
- Không cần Docker

### Bước 1: Cài dependencies

```bash
cd D:\hackathon\ai-test-gateway
pip install -r requirements.txt
```

### Bước 2: Khởi động server

```bash
python -m uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

> [!TIP]
> Flag `--reload` giúp server tự restart khi bạn sửa code — tiện cho dev.

### Bước 3: Truy cập

| URL | Mô tả |
|---|---|
| http://localhost:8000/docs | Swagger UI — test API trực tiếp |
| http://localhost:8000/redoc | ReDoc — tài liệu API dạng đọc |
| http://localhost:8000/healthz | Health check endpoint |

> [!NOTE]
> Khi chạy local, KUKSA và ADB sẽ báo warning vì `kuksa_broker_node` và `skycraft_android_node` không tồn tại. Đây là bình thường — các endpoint vẫn sẵn sàng nhận request.

### (Tuỳ chọn) Override biến môi trường

Nếu bạn có KUKSA Broker hoặc Android VM chạy ở địa chỉ khác:

```bash
# PowerShell
$env:KUKSA_BROKER_HOST = "192.168.1.100"
$env:KUKSA_BROKER_PORT = "55555"
$env:ANDROID_ADB_HOST = "192.168.1.200"
$env:ANDROID_ADB_PORT = "5555"

python -m uvicorn main:app --host 0.0.0.0 --port 8000
```

---

## 3. Build Docker Image

> [!IMPORTANT]
> Máy build Docker **cần hỗ trợ virtualization** (VT-x / AMD-V). Nếu máy local không có, dùng một trong các cách bên dưới.

### Cách A: Build trên máy có Docker (local hoặc VPS)

```bash
# 1. Copy project lên máy có Docker
cd ai-test-gateway/

# 2. Build image
docker build -t registry.local/carsky/ai-test-gateway:latest .

# 3. Kiểm tra image
docker images | grep ai-test-gateway

# 4. Test chạy thử container
docker run -d --name ai-gateway-test \
  -p 8000:8000 \
  registry.local/carsky/ai-test-gateway:latest

# 5. Kiểm tra
curl http://localhost:8000/healthz
# → {"status":"ok","service":"ai_test_gateway"}

# 6. Xem logs
docker logs ai-gateway-test

# 7. Dọn dẹp
docker stop ai-gateway-test && docker rm ai-gateway-test
```

### Cách B: Build bằng GitHub Actions (CI/CD)

Tạo file `.github/workflows/build.yml` trong repo:

```yaml
name: Build & Push Docker Image

on:
  push:
    branches: [main]

jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - name: Login to Registry
        run: |
          echo "${{ secrets.REGISTRY_PASSWORD }}" | \
          docker login registry.local -u ${{ secrets.REGISTRY_USERNAME }} --password-stdin

      - name: Build & Push
        run: |
          docker build -t registry.local/carsky/ai-test-gateway:latest .
          docker push registry.local/carsky/ai-test-gateway:latest
```

> [!TIP]
> Thay `registry.local` bằng địa chỉ registry thực tế của CarSky Platform.

### Cách C: Build trên cloud (không cần Docker local)

Nếu bạn dùng Google Cloud, AWS, hoặc Azure:

```bash
# Google Cloud Build (ví dụ)
gcloud builds submit --tag gcr.io/YOUR_PROJECT/ai-test-gateway:latest .

# AWS ECR
aws ecr get-login-password | docker login --username AWS --password-stdin YOUR_ECR_URL
docker build -t YOUR_ECR_URL/ai-test-gateway:latest .
docker push YOUR_ECR_URL/ai-test-gateway:latest
```

---

## 4. Deploy lên CarSky Platform

### Bước 1: Push image lên CarSky Registry

```bash
# Tag image cho CarSky registry (thay YOUR_REGISTRY bằng URL thực tế)
docker tag registry.local/carsky/ai-test-gateway:latest \
  YOUR_REGISTRY/carsky/ai-test-gateway:latest

# Push
docker push YOUR_REGISTRY/carsky/ai-test-gateway:latest
```

### Bước 2: Import Blueprint Node

Mở CarSky Dashboard → vào Room Blueprint Editor → thêm Container Node bằng nội dung file [blueprint_node.json](file:///d:/hackathon/ai-test-gateway/blueprint_node.json):

```json
{
  "id": "ai_test_gateway",
  "label": "AI Test Execution Server",
  "nodeType": "container",
  "config": {
    "container": {
      "image": "registry.local/carsky/ai-test-gateway:latest",
      "exposedPorts": [
        { "name": "http", "port": 8000, "protocol": "http" }
      ],
      "kuksaIntercepts": {
        "kuksa": "kuksa_broker_node:55555"
      }
    }
  },
  "pins": {
    "kuksa_pin": {
      "type": "kuksa",
      "direction": "OUTPUT",
      "target": "kuksa_broker_node"
    },
    "ethernet_pin": {
      "type": "ethernet",
      "direction": "OUTPUT",
      "target": "eth_bridge_node"
    }
  }
}
```

### Bước 3: Kết nối Pins trong Room

Trong Blueprint Editor, kéo nối:

```
┌──────────────────┐     kuksa_pin      ┌─────────────────────┐
│  ai_test_gateway │ ──────────────────→│  kuksa_broker_node  │
│  (Container)     │                    │  (KUKSA Databroker)  │
│                  │   ethernet_pin     ├─────────────────────┤
│                  │ ──────────────────→│  eth_bridge_node     │
└──────────────────┘                    │  (Ethernet Bridge)   │
                                        │         │            │
                                        │  ┌──────┴──────┐     │
                                        │  │ skycraft_    │     │
                                        │  │ android_node │     │
                                        │  │ (Android VM) │     │
                                        │  └─────────────┘     │
                                        └─────────────────────┘
```

### Bước 4: Start Room

Khởi động Room trong CarSky. Sau khi Room running, public URL sẽ là:

```
https://carsky.io/{room_id}/ai_test_gateway/http/
```

Ví dụ:
- Swagger UI: `https://carsky.io/{room_id}/ai_test_gateway/http/docs`
- Health Check: `https://carsky.io/{room_id}/ai_test_gateway/http/healthz`

---

## 5. Test API Endpoints

### Sử dụng curl

```bash
BASE_URL="http://localhost:8000"  # hoặc URL CarSky

# --- Health Check ---
curl $BASE_URL/healthz

# --- CAN: Set Vehicle Speed ---
curl -X POST $BASE_URL/api/v1/can/set-signal \
  -H "Content-Type: application/json" \
  -d '{"signal_path": "Vehicle.Speed", "value": 65.0}'

# --- LIN: Set HVAC Temperature ---
curl -X POST $BASE_URL/api/v1/lin/set-hvac-temp \
  -H "Content-Type: application/json" \
  -d '{"temperature": 24.5}'

# --- Telemetry: Get Vehicle Data ---
curl $BASE_URL/api/v1/vehicle/telemetry

# --- Android: Touch ---
curl -X POST $BASE_URL/api/v1/android/touch \
  -H "Content-Type: application/json" \
  -d '{"x": 500, "y": 800}'

# --- Android: Swipe ---
curl -X POST $BASE_URL/api/v1/android/swipe \
  -H "Content-Type: application/json" \
  -d '{"start_x": 100, "start_y": 500, "end_x": 800, "end_y": 500, "duration_ms": 300}'

# --- Android: Screenshot (save to file) ---
curl $BASE_URL/api/v1/android/screenshot --output screenshot.png

# --- Android: Start Recording ---
curl -X POST $BASE_URL/api/v1/android/record/start

# --- Android: Stop & Download Recording ---
curl -X POST $BASE_URL/api/v1/android/record/stop-and-download --output recording.mp4
```

### Sử dụng Python requests

```python
import requests

BASE = "http://localhost:8000"

# Set CAN signal
r = requests.post(f"{BASE}/api/v1/can/set-signal", json={
    "signal_path": "Vehicle.Speed",
    "value": 120.0
})
print(r.json())

# Screenshot
r = requests.get(f"{BASE}/api/v1/android/screenshot")
with open("screen.png", "wb") as f:
    f.write(r.content)
```

---

## 6. Troubleshooting

| Vấn đề | Nguyên nhân | Giải pháp |
|---|---|---|
| `KUKSA connection failed` | `kuksa_broker_node` không resolve được | Bình thường khi chạy local. Trên CarSky sẽ tự resolve |
| `Port 8000 already in use` | Process cũ chưa tắt | PowerShell: `Get-NetTCPConnection -LocalPort 8000 \| ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }` |
| `Virtualization not detected` | BIOS chưa bật VT-x | Dùng Cách B hoặc C để build Docker (không cần Docker local) |
| `ADB device not found` | Android VM chưa chạy hoặc network không thông | Kiểm tra ethernet pin đã nối đúng `eth_bridge_node` |
| `screenrecord` timeout | Quay quá 30 giây | `--time-limit 30` sẽ tự dừng sau 30s. Gọi stop-and-download để lấy file |
| `PermissionError` khi screenshot trên Windows | Windows lock file tạm | Chỉ xảy ra trên Windows local, không ảnh hưởng khi chạy trong Linux container |
