# ──────────────────────────────────────────────────────────────
# Dockerfile — CarSky Automation Test Server
# Base: python:3.11-slim (Debian Bookworm)
# Port: 8080
# ──────────────────────────────────────────────────────────────

FROM python:3.11-slim

# ── Build args / labels ────────────────────────────────────────
LABEL maintainer="CarSky QA Team"
LABEL description="Automation Test Server: FastAPI + CAN + Zenoh + ADB"

# ── System packages ────────────────────────────────────────────
# android-tools-adb : adb binary (ADB server + client)
# iproute2          : ip / ss — cần cho SocketCAN (ip link set vcan0 up)
# procps            : ps / kill — hữu ích khi debug subprocess
# can-utils         : candump, cansend — optional nhưng hữu ích cho debug
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        android-tools-adb \
        iproute2 \
        procps \
        can-utils \
    && rm -rf /var/lib/apt/lists/*

# ── Python dependencies ────────────────────────────────────────
WORKDIR /app

# Copy requirements trước để tận dụng Docker layer cache
COPY requirements.txt .

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# ── Application source ─────────────────────────────────────────
COPY main.py .
COPY aivl.dbc .

# ── Runtime configuration ──────────────────────────────────────
# ADB server cần chạy trước khi app kết nối.
# Dùng entrypoint script để khởi động adb server rồi mới chạy uvicorn.
COPY entrypoint.sh .
RUN chmod +x entrypoint.sh

EXPOSE 8080

ENTRYPOINT ["./entrypoint.sh"]
