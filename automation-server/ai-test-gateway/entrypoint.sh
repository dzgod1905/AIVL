#!/bin/bash
# entrypoint.sh — CarSky Automation Test Server
# Khởi động ADB server trước, sau đó chạy FastAPI via uvicorn.

set -e

echo "[entrypoint] Starting ADB server..."
# Khởi động adb server ở background; ignore lỗi nếu đã chạy
adb start-server || true

echo "[entrypoint] ADB server ready"
echo "[entrypoint] Starting FastAPI server on port 8080..."

exec uvicorn main:app \
    --host 0.0.0.0 \
    --port 8080 \
    --workers 1 \
    --log-level info
