"""
Automation Test Server — CarSky Platform
========================================
FastAPI backend tích hợp:
  • CAN Bus reader (python-can + cantools) — đọc vcan0, decode signals, lưu cache
  • Zenoh publisher — gửi tín hiệu GPIO ảo qua mạng LAN
  • ADB controller (adbutils) — tap, swipe, screenshot, screen record
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, Optional

import can
import cantools
import zenoh
from adbutils import AdbClient, AdbDevice
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

# ──────────────────────────────────────────────────────────────
# Configuration
# ──────────────────────────────────────────────────────────────
CAN_INTERFACE: str = "vcan0"
DBC_FILE_PATH: str = "/app/aivl.dbc"

ADB_HOST: str = "10.99.0.10"
ADB_PORT: int = 5555

RECORD_OUTPUT_PATH: str = "/sdcard/record.mp4"
LOCAL_RECORD_PATH: str = "/tmp/record.mp4"

# ──────────────────────────────────────────────────────────────
# Logging
# ──────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("automation_server")

# ──────────────────────────────────────────────────────────────
# Global State
# ──────────────────────────────────────────────────────────────
# CAN signal cache: { "MessageName": { "SignalName": value, ... }, ... }
can_cache: Dict[str, Dict[str, Any]] = {}
can_cache_lock = threading.Lock()

zenoh_session: Optional[zenoh.Session] = None
adb_device: Optional[AdbDevice] = None
record_proc: Optional[subprocess.Popen] = None
db: Optional[cantools.db.Database] = None


# ──────────────────────────────────────────────────────────────
# CAN Bus Background Reader
# ──────────────────────────────────────────────────────────────
def _can_reader_thread() -> None:
    """
    Chạy liên tục trên một luồng riêng.
    Đọc từng frame từ vcan0, decode bằng cantools, cập nhật can_cache.
    Frame có arbitration_id không nằm trong DBC sẽ bị bỏ qua (silent).
    """
    logger.info("CAN reader thread started on interface '%s'", CAN_INTERFACE)
    try:
        bus = can.interface.Bus(channel=CAN_INTERFACE, bustype="socketcan")
    except Exception as exc:
        logger.error("Failed to open CAN interface '%s': %s", CAN_INTERFACE, exc)
        return

    while True:
        try:
            msg = bus.recv(timeout=1.0)
            if msg is None:
                continue

            try:
                decoded_msg = db.decode_message(msg.arbitration_id, msg.data)
                can_msg_def = db.get_message_by_frame_id(msg.arbitration_id)
                message_name: str = can_msg_def.name

                with can_cache_lock:
                    can_cache[message_name] = {
                        k: (float(v) if isinstance(v, (int, float)) else v)
                        for k, v in decoded_msg.items()
                    }
            except KeyError:
                # ID không có trong DBC — bỏ qua silently
                pass
            except Exception:
                # Decode lỗi (frame ngắn, giá trị ngoài range, v.v.) — bỏ qua
                pass

        except can.CanError as exc:
            logger.warning("CAN read error: %s — retrying in 2s", exc)
            time.sleep(2)
        except Exception as exc:
            logger.error("Unexpected error in CAN reader: %s", exc)
            time.sleep(2)


# ──────────────────────────────────────────────────────────────
# Lifespan (startup / shutdown)
# ──────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Khởi tạo tất cả tài nguyên khi server start, dọn dẹp khi shutdown."""
    global zenoh_session, adb_device, db

    # 1. Load DBC
    logger.info("Loading DBC file: %s", DBC_FILE_PATH)
    try:
        db = cantools.db.load_file(DBC_FILE_PATH)
        logger.info("DBC loaded — %d messages defined", len(db.messages))
    except Exception as exc:
        logger.error("Failed to load DBC file: %s", exc)

    # 2. Open Zenoh Session
    logger.info("Opening Zenoh session...")
    try:
        cfg = zenoh.Config()
        zenoh_session = zenoh.open(cfg)
        logger.info("Zenoh session opened")
    except Exception as exc:
        logger.error("Failed to open Zenoh session: %s", exc)

    # 3. Connect ADB
    logger.info("Connecting ADB to %s:%d...", ADB_HOST, ADB_PORT)
    try:
        client = AdbClient(host="127.0.0.1", port=5037)
        client.connect(f"{ADB_HOST}:{ADB_PORT}")
        adb_device = client.device(f"{ADB_HOST}:{ADB_PORT}")
        logger.info("ADB connected: serial=%s", adb_device.serial)
    except Exception as exc:
        logger.error("Failed to connect ADB: %s", exc)

    # 4. Start CAN reader thread (daemon)
    if db is not None:
        t = threading.Thread(target=_can_reader_thread, daemon=True, name="can-reader")
        t.start()
        logger.info("CAN reader thread launched")
    else:
        logger.warning("CAN reader NOT started — DBC load failed")

    yield  # server đang chạy

    # Shutdown
    logger.info("Shutting down...")
    if zenoh_session is not None:
        try:
            zenoh_session.close()
        except Exception:
            pass
    if record_proc is not None and record_proc.poll() is None:
        record_proc.terminate()
    logger.info("Shutdown complete")


# ──────────────────────────────────────────────────────────────
# FastAPI App
# ──────────────────────────────────────────────────────────────
app = FastAPI(
    title="CarSky Automation Test Server",
    description="CAN Bus reader · Zenoh GPIO publisher · ADB Android controller",
    version="1.0.0",
    lifespan=lifespan,
)


# ──────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────
def _require_adb() -> AdbDevice:
    if adb_device is None:
        raise HTTPException(status_code=503, detail="ADB device not connected")
    return adb_device


def _require_zenoh() -> zenoh.Session:
    if zenoh_session is None:
        raise HTTPException(status_code=503, detail="Zenoh session not available")
    return zenoh_session


def _zenoh_publish(session: zenoh.Session, key: str, value: str) -> None:
    session.put(key, value.encode())


# ──────────────────────────────────────────────────────────────
# A. CAN Bus Endpoints
# ──────────────────────────────────────────────────────────────

@app.get(
    "/api/can/latest",
    summary="Lấy toàn bộ CAN signals mới nhất",
    tags=["CAN Bus"],
)
async def get_can_latest() -> Dict[str, Any]:
    """
    Trả về toàn bộ Message và Signal đã decode từ CAN Bus.

    Ví dụ:
    ```json
    {
        "VehicleData": {"VehicleSpeed": 120.0},
        "EngineData": {"EngineRPM": 3000.0}
    }
    ```
    """
    with can_cache_lock:
        snapshot = dict(can_cache)
    if not snapshot:
        return {"detail": "No CAN data received yet", "data": {}}
    return snapshot


@app.get(
    "/api/can/{message_name}/{signal_name}",
    summary="Lấy giá trị một Signal cụ thể",
    tags=["CAN Bus"],
)
async def get_can_signal(message_name: str, signal_name: str) -> Dict[str, Any]:
    """
    Lấy giá trị của `signal_name` trong `message_name` từ cache.
    - **404** nếu Message hoặc Signal chưa có dữ liệu.
    """
    with can_cache_lock:
        msg_data = can_cache.get(message_name)

    if msg_data is None:
        raise HTTPException(
            status_code=404,
            detail=f"Message '{message_name}' not found in cache. "
                   "No frame received yet or message not in DBC.",
        )

    if signal_name not in msg_data:
        raise HTTPException(
            status_code=404,
            detail=f"Signal '{signal_name}' not found in message '{message_name}'. "
                   f"Available signals: {list(msg_data.keys())}",
        )

    return {
        "message": message_name,
        "signal": signal_name,
        "value": msg_data[signal_name],
    }


# ──────────────────────────────────────────────────────────────
# B. GPIO via Zenoh
# ──────────────────────────────────────────────────────────────

class SpeedPayload(BaseModel):
    value: float


class RpmPayload(BaseModel):
    value: float


class AcPayload(BaseModel):
    temp: float
    ac_on: int  # 0 = OFF, 1 = ON


@app.post(
    "/api/gpio/speed",
    summary="Publish tốc độ xe qua Zenoh",
    tags=["GPIO / Zenoh"],
)
async def gpio_speed(payload: SpeedPayload):
    """Publish `value` (km/h) lên Zenoh topic **auto/eat/speed**."""
    session = _require_zenoh()
    await asyncio.get_event_loop().run_in_executor(
        None, _zenoh_publish, session, "auto/eat/speed", str(payload.value)
    )
    return {"published": True, "topic": "auto/eat/speed", "value": payload.value}


@app.post(
    "/api/gpio/rpm",
    summary="Publish RPM động cơ qua Zenoh",
    tags=["GPIO / Zenoh"],
)
async def gpio_rpm(payload: RpmPayload):
    """Publish `value` (RPM) lên Zenoh topic **auto/ecm/rpm**."""
    session = _require_zenoh()
    await asyncio.get_event_loop().run_in_executor(
        None, _zenoh_publish, session, "auto/ecm/rpm", str(payload.value)
    )
    return {"published": True, "topic": "auto/ecm/rpm", "value": payload.value}


@app.post(
    "/api/gpio/ac",
    summary="Publish trạng thái điều hòa qua Zenoh",
    tags=["GPIO / Zenoh"],
)
async def gpio_ac(payload: AcPayload):
    """
    Publish nhiệt độ và trạng thái AC lên 2 topic Zenoh:
    - **auto/vhac/temp** ← `temp`
    - **auto/vhac/ac**   ← `ac_on`
    """
    session = _require_zenoh()
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(
        None, _zenoh_publish, session, "auto/vhac/temp", str(payload.temp)
    )
    await loop.run_in_executor(
        None, _zenoh_publish, session, "auto/vhac/ac", str(payload.ac_on)
    )
    return {
        "published": True,
        "topics": {
            "auto/vhac/temp": payload.temp,
            "auto/vhac/ac": payload.ac_on,
        },
    }


# ──────────────────────────────────────────────────────────────
# C. Android ADB Control
# ──────────────────────────────────────────────────────────────

class TapPayload(BaseModel):
    x: int
    y: int


class SwipePayload(BaseModel):
    x1: int
    y1: int
    x2: int
    y2: int


@app.post(
    "/api/android/tap",
    summary="Gửi lệnh tap tới Android Automotive",
    tags=["Android ADB"],
)
async def android_tap(payload: TapPayload):
    """Thực hiện `adb shell input tap x y` trên màn hình Android Automotive."""
    device = _require_adb()
    try:
        await asyncio.get_event_loop().run_in_executor(
            None,
            lambda: device.shell(f"input tap {payload.x} {payload.y}"),
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"ADB tap failed: {exc}")
    return {"action": "tap", "x": payload.x, "y": payload.y, "status": "ok"}


@app.post(
    "/api/android/swipe",
    summary="Gửi lệnh swipe tới Android Automotive",
    tags=["Android ADB"],
)
async def android_swipe(payload: SwipePayload):
    """Thực hiện `adb shell input swipe x1 y1 x2 y2` trên màn hình Android Automotive."""
    device = _require_adb()
    try:
        await asyncio.get_event_loop().run_in_executor(
            None,
            lambda: device.shell(
                f"input swipe {payload.x1} {payload.y1} {payload.x2} {payload.y2}"
            ),
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"ADB swipe failed: {exc}")
    return {
        "action": "swipe",
        "from": {"x": payload.x1, "y": payload.y1},
        "to": {"x": payload.x2, "y": payload.y2},
        "status": "ok",
    }


@app.get(
    "/api/android/screenshot",
    summary="Chụp màn hình Android Automotive",
    tags=["Android ADB"],
    response_class=Response,
)
async def android_screenshot():
    """
    Chụp màn hình bằng `adb exec-out screencap -p`.
    Trả về PNG binary (Content-Type: image/png).
    """
    loop = asyncio.get_event_loop()

    def _do_screenshot() -> bytes:
        result = subprocess.run(
            ["adb", "-s", f"{ADB_HOST}:{ADB_PORT}", "exec-out", "screencap", "-p"],
            capture_output=True,
            timeout=15,
        )
        if result.returncode != 0:
            raise RuntimeError(result.stderr.decode(errors="replace"))
        return result.stdout

    try:
        png_bytes = await loop.run_in_executor(None, _do_screenshot)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Screenshot failed: {exc}")

    return Response(content=png_bytes, media_type="image/png")


# ──────────────────────────────────────────────────────────────
# D. Screen Recording
# ──────────────────────────────────────────────────────────────

@app.post(
    "/api/android/record/start",
    summary="Bắt đầu quay màn hình Android",
    tags=["Screen Recording"],
)
async def record_start():
    """
    Chạy `adb shell screenrecord` trong background subprocess.
    Giới hạn tối đa **180 giây**. Gọi `/record/stop` để dừng sớm.
    """
    global record_proc

    if record_proc is not None and record_proc.poll() is None:
        raise HTTPException(
            status_code=409,
            detail="Recording already in progress. Call /record/stop first.",
        )

    cmd = [
        "adb", "-s", f"{ADB_HOST}:{ADB_PORT}",
        "shell", "screenrecord",
        "--time-limit", "180",
        RECORD_OUTPUT_PATH,
    ]

    try:
        record_proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to start recording: {exc}")

    logger.info("Screen recording started (PID=%d)", record_proc.pid)
    return {
        "status": "recording_started",
        "pid": record_proc.pid,
        "output": RECORD_OUTPUT_PATH,
    }


@app.post(
    "/api/android/record/stop",
    summary="Dừng quay màn hình và kéo file về container",
    tags=["Screen Recording"],
)
async def record_stop():
    """
    Dừng subprocess quay màn hình, chờ 1.5s để file được flush,
    sau đó `adb pull` file về container tại `/tmp/record.mp4`.
    """
    global record_proc

    if record_proc is None or record_proc.poll() is not None:
        raise HTTPException(status_code=409, detail="No active recording to stop.")

    record_proc.terminate()
    try:
        record_proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        record_proc.kill()

    # Chờ thiết bị flush buffer
    await asyncio.sleep(1.5)

    def _pull_file() -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                "adb", "-s", f"{ADB_HOST}:{ADB_PORT}",
                "pull", RECORD_OUTPUT_PATH, LOCAL_RECORD_PATH,
            ],
            capture_output=True,
            timeout=30,
        )

    try:
        result = await asyncio.get_event_loop().run_in_executor(None, _pull_file)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.decode(errors="replace"))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to pull recording: {exc}")

    logger.info("Recording pulled to %s", LOCAL_RECORD_PATH)
    record_proc = None
    return {"status": "recording_stopped", "local_path": LOCAL_RECORD_PATH}


@app.get(
    "/api/android/record/download",
    summary="Tải file video quay màn hình",
    tags=["Screen Recording"],
    response_class=FileResponse,
)
async def record_download():
    """
    Trả về file `record.mp4` đã kéo về container.
    Gọi `/record/stop` trước khi download.
    """
    record_path = Path(LOCAL_RECORD_PATH)
    if not record_path.exists():
        raise HTTPException(
            status_code=404,
            detail="Recording file not found. Call /record/stop first.",
        )
    return FileResponse(
        path=str(record_path),
        media_type="video/mp4",
        filename="record.mp4",
    )


# ──────────────────────────────────────────────────────────────
# E. AI Agent Endpoints (text input, UI dump, reset)
# ──────────────────────────────────────────────────────────────

class TextPayload(BaseModel):
    text: str


@app.post(
    "/api/android/text",
    summary="Type text vao Android Automotive",
    tags=["Android ADB"],
)
async def android_text(payload: TextPayload):
    """Thuc hien `adb shell input text <text>` tren man hinh Android Automotive."""
    device = _require_adb()
    safe_text = payload.text.replace(" ", "%s")
    try:
        await asyncio.get_event_loop().run_in_executor(
            None,
            lambda: device.shell(f"input text {safe_text}"),
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"ADB text input failed: {exc}")
    return {"action": "text", "text": payload.text, "status": "ok"}


@app.post(
    "/api/android/reset",
    summary="Reset Android Automotive ve Home screen",
    tags=["Android ADB"],
)
async def android_reset():
    """Wake up, dismiss keyguard, go to home screen."""
    device = _require_adb()
    try:
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, lambda: device.shell("input keyevent KEYCODE_WAKEUP"))
        await loop.run_in_executor(None, lambda: device.shell("wm dismiss-keyguard"))
        await loop.run_in_executor(None, lambda: device.shell("input keyevent KEYCODE_HOME"))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"ADB reset failed: {exc}")
    return {"action": "reset", "status": "ok"}


@app.get(
    "/api/android/elements",
    summary="Dump UI hierarchy tu Android Automotive",
    tags=["Android ADB"],
)
async def android_elements():
    """
    Dump UI hierarchy bang uiautomator va parse thanh danh sach elements.
    Tra ve JSON voi truong `elements` chua cac element co `type`, `text`, `bbox`, `state`, `id`.
    """
    import re
    import xml.etree.ElementTree as ET

    device = _require_adb()

    def _dump_and_parse() -> list:
        # Try stdout dump first
        out = device.shell("uiautomator dump /dev/tty")
        xml_str = out if out.strip().startswith("<?xml") else None

        if xml_str is None:
            # Fallback to file dump
            device.shell("uiautomator dump /sdcard/window_dump.xml")
            xml_str = device.shell("cat /sdcard/window_dump.xml")
            device.shell("rm /sdcard/window_dump.xml")

        if not xml_str or not xml_str.strip().startswith("<?xml"):
            return []

        root = ET.fromstring(xml_str.strip())
        els = []

        def _traverse(node):
            bounds_str = node.attrib.get("bounds", "")
            if bounds_str and bounds_str != "[0,0][0,0]":
                m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds_str)
                if m:
                    x1, y1, x2, y2 = map(int, m.groups())
                    els.append({
                        "type": node.attrib.get("class", "").split(".")[-1],
                        "text": node.attrib.get("text", "") or node.attrib.get("content-desc", ""),
                        "bbox": [x1, y1, x2, y2],
                        "state": "checked" if node.attrib.get("checked") == "true" else None,
                        "id": node.attrib.get("resource-id", ""),
                    })
            for child in node:
                _traverse(child)

        _traverse(root)
        return els

    try:
        elements = await asyncio.get_event_loop().run_in_executor(None, _dump_and_parse)
    except Exception as exc:
        logger.error("UI dump failed: %s", exc)
        elements = []

    return {"elements": elements}


# ──────────────────────────────────────────────────────────────
# Health Check
# ──────────────────────────────────────────────────────────────

@app.get("/health", summary="Health check", tags=["System"])
async def health():
    """Kiem tra trang thai ket noi cua cac subsystem."""
    return {
        "status": "ok",
        "dbc_loaded": db is not None,
        "zenoh_connected": zenoh_session is not None,
        "adb_connected": adb_device is not None,
        "can_messages_cached": len(can_cache),
    }

