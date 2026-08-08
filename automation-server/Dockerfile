FROM python:3.11-slim
WORKDIR /app
RUN pip install --no-cache-dir "fastapi>=0.110" "uvicorn[standard]>=0.29" "pillow>=10.0"
# main.py imports simulator unconditionally; adb_device is the DEVICE_BACKEND=adb
# path (needs the adb binary mounted/installed to actually drive hardware).
COPY main.py simulator.py adb_device.py ./
EXPOSE 8002
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8002"]
