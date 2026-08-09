# =============================================================
# AI Test Execution Gateway — Container Image
# =============================================================
# Base: python:3.11-slim  |  Exposed: 8000/tcp (HTTP)
# =============================================================

FROM python:3.11-slim AS base

# ---- OS-level dependencies ----
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        android-tools-adb \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# ---- Python dependencies (cached layer) ----
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Application source ----
COPY main.py .

# ---- Runtime configuration ----
ENV KUKSA_BROKER_HOST=kuksa_broker_node \
    KUKSA_BROKER_PORT=55555 \
    ANDROID_ADB_HOST=skycraft_android_node \
    ANDROID_ADB_PORT=5555

EXPOSE 8000

# Start ADB server, then launch FastAPI via uvicorn
CMD ["sh", "-c", "adb start-server && uvicorn main:app --host 0.0.0.0 --port 8000"]
