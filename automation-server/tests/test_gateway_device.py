"""
Integration test for GatewayDevice <-> AiVL Automation Server.

Spins up a mock AiVL server (FastAPI) that imitates the real server's
API surface, then exercises every GatewayDevice method against it.

Run:
    cd automation-server
    python tests/test_gateway_device.py
"""
from __future__ import annotations

import base64
import io
import os
import struct
import sys
import threading
import time
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI
from pydantic import BaseModel

# ────────────────────────────────────────────────────────────────
# Mock AiVL Automation Server
# ────────────────────────────────────────────────────────────────

mock_app = FastAPI(title="Mock AiVL Automation Server")

_call_log: list[dict[str, Any]] = []

def _log_call(endpoint: str, body: dict | None = None):
    _call_log.append({"endpoint": endpoint, "body": body, "ts": time.time()})


# --- Minimal 1x1 PNG for screenshot testing ---
def _make_png(w: int = 1280, h: int = 800) -> bytes:
    header = b"\x89PNG\r\n\x1a\n"
    ihdr_data = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    import zlib
    ihdr_crc = zlib.crc32(b"IHDR" + ihdr_data) & 0xFFFFFFFF
    ihdr_chunk = struct.pack(">I", 13) + b"IHDR" + ihdr_data + struct.pack(">I", ihdr_crc)
    raw_data = b""
    for _row in range(h):
        raw_data += b"\x00" + b"\xff" * (w * 3)
    compressed = zlib.compress(raw_data)
    idat_crc = zlib.crc32(b"IDAT" + compressed) & 0xFFFFFFFF
    idat_chunk = struct.pack(">I", len(compressed)) + b"IDAT" + compressed + struct.pack(">I", idat_crc)
    iend_crc = zlib.crc32(b"IEND") & 0xFFFFFFFF
    iend_chunk = struct.pack(">I", 0) + b"IEND" + struct.pack(">I", iend_crc)
    return header + ihdr_chunk + idat_chunk + iend_chunk


MOCK_PNG = _make_png(1280, 800)


# --- Health ---
@mock_app.get("/health")
def mock_health():
    _log_call("/health")
    return {
        "status": "ok",
        "dbc_loaded": True,
        "zenoh_connected": True,
        "adb_connected": True,
        "can_messages_cached": 3,
    }


# --- Android endpoints ---
from fastapi.responses import Response

@mock_app.get("/api/android/screenshot")
def mock_screenshot():
    _log_call("/api/android/screenshot")
    return Response(content=MOCK_PNG, media_type="image/png")


class TapPayload(BaseModel):
    x: int
    y: int

@mock_app.post("/api/android/tap")
def mock_tap(body: TapPayload):
    _log_call("/api/android/tap", {"x": body.x, "y": body.y})
    return {"action": "tap", "x": body.x, "y": body.y, "status": "ok"}


class SwipePayload(BaseModel):
    x1: int
    y1: int
    x2: int
    y2: int

@mock_app.post("/api/android/swipe")
def mock_swipe(body: SwipePayload):
    _log_call("/api/android/swipe", {"x1": body.x1, "y1": body.y1,
                                      "x2": body.x2, "y2": body.y2})
    return {"action": "swipe", "from": {"x": body.x1, "y": body.y1},
            "to": {"x": body.x2, "y": body.y2}, "status": "ok"}


class TextPayload(BaseModel):
    text: str

@mock_app.post("/api/android/text")
def mock_text(body: TextPayload):
    _log_call("/api/android/text", {"text": body.text})
    return {"action": "text", "text": body.text, "status": "ok"}


@mock_app.post("/api/android/reset")
def mock_reset():
    _log_call("/api/android/reset")
    return {"action": "reset", "status": "ok"}


@mock_app.get("/api/android/elements")
def mock_elements():
    _log_call("/api/android/elements")
    return {"elements": [
        {"type": "Button", "text": "Mock Element", "bbox": [0, 0, 100, 50],
         "state": None, "id": "com.test/button1"},
    ]}


# --- Screen recording ---
@mock_app.post("/api/android/record/start")
def mock_record_start():
    _log_call("/api/android/record/start")
    return {"status": "recording_started", "pid": 12345,
            "output": "/sdcard/record.mp4"}


@mock_app.post("/api/android/record/stop")
def mock_record_stop():
    _log_call("/api/android/record/stop")
    return {"status": "recording_stopped", "local_path": "/tmp/record.mp4"}


@mock_app.get("/api/android/record/download")
def mock_record_download():
    _log_call("/api/android/record/download")
    return Response(content=b"MOCK_VIDEO_MP4", media_type="video/mp4")


# --- CAN Bus ---
_mock_can_cache = {
    "EngineData": {"EngineRPM": 3000.0},
    "VehicleData": {"VehicleSpeed": 120.0},
    "ClimateData": {"TargetTemp": 22.5, "ACState": 1},
}

@mock_app.get("/api/can/latest")
def mock_can_latest():
    _log_call("/api/can/latest")
    return _mock_can_cache


@mock_app.get("/api/can/{message_name}/{signal_name}")
def mock_can_signal(message_name: str, signal_name: str):
    _log_call(f"/api/can/{message_name}/{signal_name}")
    msg = _mock_can_cache.get(message_name)
    if msg and signal_name in msg:
        return {"message": message_name, "signal": signal_name,
                "value": msg[signal_name]}
    return {"detail": "not found"}


# --- GPIO / Zenoh ---
class SpeedPayload(BaseModel):
    value: float

@mock_app.post("/api/gpio/speed")
def mock_gpio_speed(body: SpeedPayload):
    _log_call("/api/gpio/speed", {"value": body.value})
    return {"published": True, "topic": "auto/eat/speed", "value": body.value}


class RpmPayload(BaseModel):
    value: float

@mock_app.post("/api/gpio/rpm")
def mock_gpio_rpm(body: RpmPayload):
    _log_call("/api/gpio/rpm", {"value": body.value})
    return {"published": True, "topic": "auto/ecm/rpm", "value": body.value}


class AcPayload(BaseModel):
    temp: float
    ac_on: int

@mock_app.post("/api/gpio/ac")
def mock_gpio_ac(body: AcPayload):
    _log_call("/api/gpio/ac", {"temp": body.temp, "ac_on": body.ac_on})
    return {"published": True, "topics": {
        "auto/vhac/temp": body.temp,
        "auto/vhac/ac": body.ac_on,
    }}


# ────────────────────────────────────────────────────────────────
# Test helpers
# ────────────────────────────────────────────────────────────────
MOCK_PORT = 18765
AUTO_PORT = 18766


def _start_mock_server():
    print("[MOCK] Starting mock AiVL server...")
    cfg = uvicorn.Config(mock_app, host="127.0.0.1", port=MOCK_PORT,
                         log_level="error")
    server = uvicorn.Server(cfg)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(30):
        try:
            httpx.get(f"http://127.0.0.1:{MOCK_PORT}/health", timeout=1)
            print(f"   Mock server ready at http://127.0.0.1:{MOCK_PORT}")
            return server
        except Exception:
            time.sleep(0.3)
    raise RuntimeError("Mock server failed to start")


# ────────────────────────────────────────────────────────────────
# GatewayDevice unit tests
# ────────────────────────────────────────────────────────────────

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gateway_device import GatewayDevice


def test_info(dev):
    """info() should return device metadata."""
    info = dev.info()
    assert info["backend"] == "gateway"
    assert info["width"] == 1280
    assert info["height"] == 800
    assert info["gateway_status"] == "ok"
    print(f"  PASS info(): {info}")


def test_screenshot(dev):
    """screenshot() should return PNG bytes + dimensions."""
    png, w, h = dev.screenshot()
    assert len(png) > 100
    assert w == 1280 and h == 800
    print(f"  PASS screenshot(): {len(png)} bytes, {w}x{h}")


def test_screenshot_b64(dev):
    """screenshot_b64() should return base64 string."""
    data = dev.screenshot_b64()
    assert "image_b64" in data
    assert len(data["image_b64"]) > 100
    print(f"  PASS screenshot_b64(): {len(data['image_b64'])} chars base64")


def test_tap(dev):
    """tap() should POST to /api/android/tap."""
    result = dev.tap(500, 300)
    assert result["ok"] is True
    call = [c for c in _call_log if c["endpoint"] == "/api/android/tap"][-1]
    assert call["body"]["x"] == 500
    print(f"  PASS tap(500, 300): {result}")


def test_swipe(dev):
    """swipe() should POST to /api/android/swipe."""
    result = dev.swipe(100, 400, 800, 400)
    assert result["ok"] is True
    call = [c for c in _call_log if c["endpoint"] == "/api/android/swipe"][-1]
    assert call["body"]["x1"] == 100
    assert call["body"]["x2"] == 800
    print(f"  PASS swipe(100,400 -> 800,400): {result}")


def test_input_text(dev):
    """input_text() should POST to /api/android/text."""
    result = dev.input_text("hello world")
    assert result["ok"] is True
    call = [c for c in _call_log if c["endpoint"] == "/api/android/text"][-1]
    assert call["body"]["text"] == "hello world"
    print(f"  PASS input_text('hello world'): {result}")


def test_elements(dev):
    """elements() should GET /api/android/elements."""
    els = dev.elements()
    assert len(els) == 1
    assert els[0]["text"] == "Mock Element"
    print(f"  PASS elements(): {len(els)} elements")


def test_reset(dev):
    """reset() should POST to /api/android/reset."""
    dev.reset()
    call = [c for c in _call_log if c["endpoint"] == "/api/android/reset"]
    assert len(call) > 0
    print(f"  PASS reset(): completed")


def test_can_latest(dev):
    """vhal_all() should GET /api/can/latest."""
    data = dev.vhal_all()
    assert "VehicleData.VehicleSpeed" in data
    assert data["VehicleData.VehicleSpeed"] == 120.0
    print(f"  PASS vhal_all(): {data}")


def test_can_signal(dev):
    """vhal_get() should read specific CAN signal."""
    result = dev.vhal_get("HVAC_TEMPERATURE_SET")
    assert result["ok"] is True
    assert result["value"] == 22.5
    print(f"  PASS vhal_get('HVAC_TEMPERATURE_SET'): {result['value']}")


def test_gpio_speed(dev):
    """vhal_set() should POST to /api/gpio/speed."""
    result = dev.vhal_set("VEHICLE_SPEED", 100.0)
    assert result["ok"] is True
    print(f"  PASS vhal_set('VEHICLE_SPEED', 100.0): {result}")


def test_gpio_rpm(dev):
    """vhal_set() should POST to /api/gpio/rpm."""
    result = dev.vhal_set("ENGINE_RPM", 4000.0)
    assert result["ok"] is True
    print(f"  PASS vhal_set('ENGINE_RPM', 4000.0): {result}")


def test_gpio_ac(dev):
    """vhal_set() should POST to /api/gpio/ac."""
    result = dev.vhal_set("HVAC_TEMPERATURE_SET", 24.5)
    assert result["ok"] is True
    print(f"  PASS vhal_set('HVAC_TEMPERATURE_SET', 24.5): {result}")


def test_start_recording(dev):
    """start_recording() should POST to /api/android/record/start."""
    result = dev.start_recording()
    assert result["ok"] is True
    print(f"  PASS start_recording(): {result}")


def test_stop_recording(dev):
    """stop_recording() should POST /record/stop + GET /record/download."""
    video = dev.stop_recording()
    assert len(video) > 0
    print(f"  PASS stop_recording(): {len(video)} bytes")


def test_events(dev):
    """events() should return log entries."""
    evts = dev.events()
    assert len(evts) > 0
    print(f"  PASS events(): {len(evts)} entries")


# ────────────────────────────────────────────────────────────────
# Automation-server route tests
# ────────────────────────────────────────────────────────────────

def test_automation_server_routes(base_url: str):
    """Test all /device/* routes via the automation-server."""
    client = httpx.Client(timeout=30)
    api = base_url

    print("\n  [ROUTE] Testing automation-server /device/* routes -> gateway\n")

    # /health
    r = client.get(f"{api}/health")
    assert r.status_code == 200
    data = r.json()
    assert data["backend"] == "gateway"
    print(f"  PASS GET /health: backend={data['backend']}")

    # /device/state
    r = client.get(f"{api}/device/state")
    assert r.status_code == 200
    data = r.json()
    assert data["width"] == 1280
    print(f"  PASS GET /device/state: {data['width']}x{data['height']}")

    # /device/screenshot
    r = client.get(f"{api}/device/screenshot")
    assert r.status_code == 200
    data = r.json()
    assert "image_b64" in data
    print(f"  PASS GET /device/screenshot: {len(data['image_b64'])} chars")

    # /device/tap
    r = client.post(f"{api}/device/tap", json={"x": 100, "y": 200})
    assert r.status_code == 200
    data = r.json()
    assert data.get("ok") is True
    print(f"  PASS POST /device/tap: {data}")

    # /device/swipe
    r = client.post(f"{api}/device/swipe",
                    json={"x1": 100, "y1": 200, "x2": 500, "y2": 200})
    assert r.status_code == 200
    data = r.json()
    assert data.get("ok") is True
    print(f"  PASS POST /device/swipe: {data}")

    # /device/text
    r = client.post(f"{api}/device/text", json={"text": "hello"})
    assert r.status_code == 200
    data = r.json()
    assert data.get("ok") is True
    print(f"  PASS POST /device/text: {data}")

    # /device/elements
    r = client.get(f"{api}/device/elements")
    assert r.status_code == 200
    data = r.json()
    assert len(data["elements"]) == 1
    print(f"  PASS GET /device/elements: {len(data['elements'])} elements")

    # /device/reset
    r = client.post(f"{api}/device/reset")
    assert r.status_code == 200
    print(f"  PASS POST /device/reset: {r.json()}")

    # /device/events
    r = client.get(f"{api}/device/events")
    assert r.status_code == 200
    data = r.json()
    assert len(data["events"]) > 0
    print(f"  PASS GET /device/events: {len(data['events'])} entries")

    print("\n  [OK] All automation-server route tests PASSED!")


# ────────────────────────────────────────────────────────────────
# Main
# ────────────────────────────────────────────────────────────────

def main():
    print("=" * 64)
    print("  GatewayDevice Integration Test (AiVL API)")
    print("=" * 64)

    # 1. Start mock server
    _start_mock_server()

    # 2. Test GatewayDevice directly
    dev = GatewayDevice(base_url=f"http://127.0.0.1:{MOCK_PORT}")

    print("\n[TEST] Testing GatewayDevice methods:\n")
    unit_tests = [
        test_info,
        test_screenshot,
        test_screenshot_b64,
        test_tap,
        test_swipe,
        test_input_text,
        test_elements,
        test_reset,
        test_can_latest,
        test_can_signal,
        test_gpio_speed,
        test_gpio_rpm,
        test_gpio_ac,
        test_start_recording,
        test_stop_recording,
        test_events,
    ]

    passed = 0
    failed = 0
    for fn in unit_tests:
        try:
            fn(dev)
            passed += 1
        except Exception as exc:
            print(f"  FAIL {fn.__name__}: {exc}")
            failed += 1

    print(f"\n  GatewayDevice: {passed} passed, {failed} failed")

    if failed > 0:
        print(f"\n  [WARN]  {failed} test(s) FAILED")

    # 3. Test automation-server routes
    os.environ["DEVICE_BACKEND"] = "gateway"
    os.environ["GATEWAY_URL"] = f"http://127.0.0.1:{MOCK_PORT}"
    os.environ["AUTOMATION_API_TOKEN"] = ""

    print(f"\n[START] Starting automation-server with DEVICE_BACKEND=gateway...")

    from main import app as auto_app
    auto_cfg = uvicorn.Config(auto_app, host="127.0.0.1", port=AUTO_PORT,
                              log_level="warning")
    auto_server = uvicorn.Server(auto_cfg)
    auto_t = threading.Thread(target=auto_server.run, daemon=True)
    auto_t.start()

    auto_url = f"http://127.0.0.1:{AUTO_PORT}"
    for _ in range(30):
        try:
            httpx.get(f"{auto_url}/health", timeout=1)
            print(f"   Automation-server ready at {auto_url}")
            break
        except Exception:
            time.sleep(0.3)

    try:
        test_automation_server_routes(auto_url)
    except Exception as exc:
        print(f"\n  FAIL Automation-server route test failed: {exc}")
        failed += 1

    # Summary
    print()
    print("=" * 64)
    if failed == 0:
        print("  PASS ALL TESTS PASSED")
    else:
        print(f"  [WARN]  {failed} test(s) FAILED")
    print("=" * 64)

    sys.exit(1 if failed > 0 else 0)


if __name__ == "__main__":
    main()
