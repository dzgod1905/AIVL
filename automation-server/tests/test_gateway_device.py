"""Integration test for the gateway device backend.

Spins up a MOCK ai-test-gateway server (mimics the real one's API contract)
and tests every method of GatewayDevice against it.  Run with:

    cd automation-server
    python -m pytest tests/test_gateway_device.py -v

Or standalone:

    cd automation-server
    python tests/test_gateway_device.py
"""
from __future__ import annotations

import base64
import io
import json
import struct
import sys
import threading
import time
from pathlib import Path
from typing import Any

# ---- make automation-server importable when running from tests/ ----
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ---- mock PNG generator ---------------------------------------------------

def _make_png(width: int = 1280, height: int = 800) -> bytes:
    """Create a minimal valid PNG file (1×1 pixel scaled header).

    We only need the header to be parseable; the actual pixel data is a
    valid but tiny IDAT so PIL can open it if needed.
    """
    from PIL import Image
    img = Image.new("RGB", (width, height), color=(30, 30, 30))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


MOCK_PNG = _make_png(1280, 800)

# ---- mock ai-test-gateway server ------------------------------------------

from fastapi import FastAPI
from fastapi.responses import Response
from pydantic import BaseModel

mock_app = FastAPI(title="Mock AI Test Gateway")

# track calls for assertions
_call_log: list[dict[str, Any]] = []


def _log_call(endpoint: str, body: dict | None = None) -> None:
    _call_log.append({"endpoint": endpoint, "body": body, "ts": time.time()})


class TouchReq(BaseModel):
    x: int
    y: int

class SwipeReq(BaseModel):
    start_x: int
    start_y: int
    end_x: int
    end_y: int
    duration_ms: int = 300

class SetSignalReq(BaseModel):
    signal_path: str
    value: float

class SetHvacReq(BaseModel):
    temperature: float


@mock_app.get("/healthz")
def mock_healthz():
    _log_call("/healthz")
    return {"status": "ok", "service": "ai_test_gateway"}


@mock_app.post("/api/v1/android/touch")
def mock_touch(body: TouchReq):
    _log_call("/api/v1/android/touch", {"x": body.x, "y": body.y})
    return {"status": "success", "action": "tap", "x": body.x, "y": body.y}


@mock_app.post("/api/v1/android/swipe")
def mock_swipe(body: SwipeReq):
    _log_call("/api/v1/android/swipe", body.model_dump())
    return {"status": "success", "action": "swipe"}


@mock_app.get("/api/v1/android/screenshot")
def mock_screenshot():
    _log_call("/api/v1/android/screenshot")
    return Response(content=MOCK_PNG, media_type="image/png")


class TextReq(BaseModel):
    text: str

@mock_app.post("/api/v1/android/text")
def mock_text(body: TextReq):
    _log_call("/api/v1/android/text", {"text": body.text})
    return {"status": "success", "action": "text", "text": body.text}

@mock_app.post("/api/v1/android/reset")
def mock_reset():
    _log_call("/api/v1/android/reset")
    return {"status": "success", "action": "reset"}

@mock_app.get("/api/v1/android/elements")
def mock_elements():
    _log_call("/api/v1/android/elements")
    return {"elements": [{"type": "button", "text": "Mock Element", "bbox": [0,0,10,10]}]}

@mock_app.post("/api/v1/android/record/start")
def mock_record_start():
    _log_call("/api/v1/android/record/start")
    return {"status": "success", "message": "Started screen recording on the Android VM."}


@mock_app.post("/api/v1/android/record/stop-and-download")
def mock_record_stop():
    _log_call("/api/v1/android/record/stop-and-download")
    # Return a small fake MP4 header
    return Response(content=b"FAKE_MP4_DATA", media_type="video/mp4")


@mock_app.post("/api/v1/can/set-signal")
def mock_can_set(body: SetSignalReq):
    _log_call("/api/v1/can/set-signal", body.model_dump())
    return {"status": "success", "signal": body.signal_path, "value": body.value}


@mock_app.post("/api/v1/lin/set-hvac-temp")
def mock_lin_hvac(body: SetHvacReq):
    _log_call("/api/v1/lin/set-hvac-temp", {"temperature": body.temperature})
    return {"status": "success", "action": "set_lin_hvac_temp", "value": body.temperature}


@mock_app.get("/api/v1/vehicle/telemetry")
def mock_telemetry():
    _log_call("/api/v1/vehicle/telemetry")
    return {"speed_kmh": 65.0, "hvac_temp_degc": 22.5}


# ---- server lifecycle ------------------------------------------------------

_server_thread: threading.Thread | None = None
_server_started = threading.Event()
MOCK_PORT = 18765  # unlikely to conflict


def _run_mock_server() -> None:
    import uvicorn
    config = uvicorn.Config(
        mock_app, host="127.0.0.1", port=MOCK_PORT,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    _server_started.set()
    server.run()


def start_mock() -> str:
    """Start mock server in background, return base URL."""
    global _server_thread
    _call_log.clear()
    _server_thread = threading.Thread(target=_run_mock_server, daemon=True)
    _server_thread.start()
    _server_started.wait(timeout=10)
    # Give uvicorn a moment to bind
    time.sleep(0.5)
    return f"http://127.0.0.1:{MOCK_PORT}"


# ---- tests -----------------------------------------------------------------

def test_healthz_and_info(dev):
    """info() should call /healthz and return gateway metadata."""
    info = dev.info()
    assert info["backend"] == "gateway"
    assert info["gateway_status"] == "ok"
    assert info["width"] == 1280
    assert info["height"] == 800
    print(f"  PASS info(): {info}")


def test_screenshot(dev):
    """screenshot() should return valid PNG bytes with correct dimensions."""
    png, w, h = dev.screenshot()
    assert png[:8] == b"\x89PNG\r\n\x1a\n", "Not a valid PNG"
    assert w == 1280
    assert h == 800
    assert len(png) > 100
    print(f"  PASS screenshot(): {len(png)} bytes, {w}x{h}")


def test_screenshot_b64(dev):
    """screenshot_b64() should return base64-encoded PNG."""
    data = dev.screenshot_b64()
    assert "image_b64" in data
    assert data["width"] == 1280
    assert data["height"] == 800
    assert data["format"] == "png"
    # Verify base64 decodes to valid PNG
    raw = base64.b64decode(data["image_b64"])
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    print(f"  PASS screenshot_b64(): {len(data['image_b64'])} chars base64")


def test_tap(dev):
    """tap() should POST to /api/v1/android/touch."""
    result = dev.tap(500, 300)
    assert result["ok"] is True
    # Verify the mock received the right coordinates
    call = [c for c in _call_log if c["endpoint"] == "/api/v1/android/touch"][-1]
    assert call["body"]["x"] == 500
    assert call["body"]["y"] == 300
    print(f"  PASS tap(500, 300): {result}")


def test_swipe(dev):
    """swipe() should POST to /api/v1/android/swipe."""
    result = dev.swipe(100, 400, 800, 400, 300)
    assert result["ok"] is True
    call = [c for c in _call_log if c["endpoint"] == "/api/v1/android/swipe"][-1]
    assert call["body"]["start_x"] == 100
    assert call["body"]["end_x"] == 800
    print(f"  PASS swipe(100,400 -> 800,400): {result}")


def test_input_text(dev):
    """input_text() should POST to /api/v1/android/text."""
    result = dev.input_text("hello world")
    assert result["ok"] is True
    call = [c for c in _call_log if c["endpoint"] == "/api/v1/android/text"][-1]
    assert call["body"]["text"] == "hello world"
    print(f"  PASS input_text('hello world'): {result}")


def test_elements(dev):
    """elements() should GET /api/v1/android/elements."""
    els = dev.elements()
    assert len(els) == 1
    assert els[0]["text"] == "Mock Element"
    print(f"  PASS elements(): {len(els)} elements")


def test_vhal_get_telemetry(dev):
    """vhal_get() should read from /api/v1/vehicle/telemetry."""
    # Direct VSS path
    result = dev.vhal_get("Vehicle.Speed")
    assert result["ok"] is True
    assert result["value"] == 65.0
    print(f"  PASS vhal_get('Vehicle.Speed'): {result['value']}")

    # Mapped prop name
    result = dev.vhal_get("HVAC_TEMPERATURE_SET")
    assert result["ok"] is True
    assert result["value"] == 22.5
    print(f"  PASS vhal_get('HVAC_TEMPERATURE_SET'): {result['value']}")


def test_vhal_get_unknown(dev):
    """vhal_get() for an unknown prop should return ok:false."""
    result = dev.vhal_get("UNKNOWN_PROP")
    assert result["ok"] is False
    print(f"  PASS vhal_get('UNKNOWN_PROP'): {result['error'][:60]}")


def test_vhal_all(dev):
    """vhal_all() should return mapped telemetry values."""
    values = dev.vhal_all()
    assert "Vehicle.Speed" in values
    assert values["Vehicle.Speed"] == 65.0
    print(f"  PASS vhal_all(): {values}")


def test_vhal_set_can(dev):
    """vhal_set() should POST to /api/v1/can/set-signal."""
    result = dev.vhal_set("Vehicle.Speed", 120.0)
    assert result["ok"] is True
    call = [c for c in _call_log if c["endpoint"] == "/api/v1/can/set-signal"][-1]
    assert call["body"]["signal_path"] == "Vehicle.Speed"
    assert call["body"]["value"] == 120.0
    print(f"  PASS vhal_set('Vehicle.Speed', 120.0): {result}")


def test_vhal_set_hvac(dev):
    """vhal_set() for HVAC temp should POST to /api/v1/lin/set-hvac-temp."""
    result = dev.vhal_set("HVAC_TEMPERATURE_SET", 24.5, area="left")
    assert result["ok"] is True
    call = [c for c in _call_log if c["endpoint"] == "/api/v1/lin/set-hvac-temp"][-1]
    assert call["body"]["temperature"] == 24.5
    print(f"  PASS vhal_set('HVAC_TEMPERATURE_SET', 24.5): {result}")


def test_set_theme_stub(dev):
    """set_theme() should return ok:false (stub)."""
    result = dev.set_theme("night")
    assert result["ok"] is False
    print(f"  PASS set_theme() stub: {result['error'][:60]}")


def test_set_layout_stub(dev):
    """set_layout() should return ok:false (stub)."""
    result = dev.set_layout("shifted")
    assert result["ok"] is False
    print(f"  PASS set_layout() stub: {result['error'][:60]}")


def test_reset(dev):
    """reset() should be a no-op (no error)."""
    dev.reset()
    print(f"  PASS reset(): no-op completed")


def test_events(dev):
    """events() should return the internal event log."""
    events = dev.events(limit=10)
    assert isinstance(events, list)
    assert len(events) > 0  # earlier tests logged events
    print(f"  PASS events(): {len(events)} entries")


def test_start_recording(dev):
    """start_recording() should POST to /api/v1/android/record/start."""
    result = dev.start_recording()
    assert result["ok"] is True
    print(f"  PASS start_recording(): {result}")


def test_stop_recording(dev):
    """stop_recording() should POST to /api/v1/android/record/stop-and-download."""
    data = dev.stop_recording()
    assert len(data) > 0
    print(f"  PASS stop_recording(): {len(data)} bytes")


# ---- end-to-end integration test with automation-server routes ------------

def test_automation_server_routes(base_url: str):
    """Test that the automation-server /device/* routes work with the gateway backend."""
    import httpx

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
    assert data["backend"] == "gateway"
    assert data["width"] == 1280
    print(f"  PASS GET /device/state: {data['width']}x{data['height']}")

    # /device/screenshot
    r = client.get(f"{api}/device/screenshot")
    assert r.status_code == 200
    data = r.json()
    assert "image_b64" in data
    assert data["width"] == 1280
    print(f"  PASS GET /device/screenshot: {len(data['image_b64'])} chars")

    # /device/tap
    r = client.post(f"{api}/device/tap", json={"x": 640, "y": 400})
    assert r.status_code == 200
    data = r.json()
    assert data.get("ok") is True
    print(f"  PASS POST /device/tap: {data}")

    # /device/swipe
    r = client.post(f"{api}/device/swipe", json={
        "x1": 100, "y1": 400, "x2": 800, "y2": 400, "duration_ms": 300,
    })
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

    # /device/vhal (telemetry read)
    r = client.get(f"{api}/device/vhal", params={"prop": "Vehicle.Speed"})
    assert r.status_code == 200
    data = r.json()
    assert data.get("ok") is True
    assert data["value"] == 65.0
    print(f"  PASS GET /device/vhal: speed={data['value']}")

    # /device/vhal/all
    r = client.get(f"{api}/device/vhal/all")
    assert r.status_code == 200
    data = r.json()
    assert "Vehicle.Speed" in data.get("vhal", {})
    print(f"  PASS GET /device/vhal/all: {data.get('vhal', {})}")

    # /device/vhal POST (inject signal)
    r = client.post(f"{api}/device/vhal", json={
        "prop": "Vehicle.Speed", "value": 100.0,
    })
    assert r.status_code == 200
    data = r.json()
    assert data.get("ok") is True
    print(f"  PASS POST /device/vhal (inject): {data}")

    # /device/reset
    r = client.post(f"{api}/device/reset")
    assert r.status_code == 200
    print(f"  PASS POST /device/reset: {r.json()}")

    # /device/events
    r = client.get(f"{api}/device/events", params={"limit": 5})
    assert r.status_code == 200
    data = r.json()
    assert isinstance(data["events"], list)
    print(f"  PASS GET /device/events: {len(data['events'])} entries")

    # /catalog
    r = client.get(f"{api}/catalog")
    assert r.status_code == 200
    catalog = r.json()
    tool_ids = [t["id"] for t in catalog]
    assert "hmi_touch" in tool_ids
    assert "screenshot_record" in tool_ids
    print(f"  PASS GET /catalog: {len(catalog)} tools")

    # /invoke (hmi_touch)
    r = client.post(f"{api}/invoke", json={
        "unitId": "hmi_touch",
        "input": {"x": 500, "y": 300, "command": "tap"},
    })
    assert r.status_code == 200
    run_id = r.json()["runId"]
    print(f"  PASS POST /invoke (hmi_touch tap): runId={run_id}")

    # /invoke/{runId} (get result)
    r = client.get(f"{api}/invoke/{run_id}")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "done"
    print(f"  PASS GET /invoke/{run_id}: status={data['status']}")

    # /invoke (screenshot_record)
    r = client.post(f"{api}/invoke", json={
        "unitId": "screenshot_record",
        "input": {},
    })
    assert r.status_code == 200
    run_id = r.json()["runId"]
    r = client.get(f"{api}/invoke/{run_id}")
    data = r.json()
    assert "image_b64" in data.get("output", {})
    print(f"  PASS POST /invoke (screenshot_record): got image_b64")

    client.close()
    print("\n  [OK] All automation-server route tests PASSED!")


# ---- main ------------------------------------------------------------------

def main() -> int:
    print("=" * 64)
    print("  GatewayDevice Integration Test")
    print("=" * 64)

    # Step 1: Start mock ai-test-gateway
    print("\n[MOCK] Starting mock ai-test-gateway server...")
    mock_url = start_mock()
    print(f"   Mock server ready at {mock_url}\n")

    # Step 2: Test GatewayDevice directly
    print("[TEST] Testing GatewayDevice methods:\n")
    from gateway_device import GatewayDevice
    dev = GatewayDevice(base_url=mock_url, timeout=30)

    tests = [
        test_healthz_and_info,
        test_screenshot,
        test_screenshot_b64,
        test_tap,
        test_swipe,
        test_input_text,
        test_elements,
        test_vhal_get_telemetry,
        test_vhal_get_unknown,
        test_vhal_all,
        test_vhal_set_can,
        test_vhal_set_hvac,
        test_set_theme_stub,
        test_set_layout_stub,
        test_reset,
        test_events,
        test_start_recording,
        test_stop_recording,
    ]

    passed = 0
    failed = 0
    for test_fn in tests:
        try:
            test_fn(dev)
            passed += 1
        except Exception as exc:
            print(f"  FAIL {test_fn.__name__}: {exc}")
            failed += 1

    print(f"\n  GatewayDevice: {passed} passed, {failed} failed\n")

    # Step 3: Start automation-server with gateway backend and test routes
    print("[START] Starting automation-server with DEVICE_BACKEND=gateway...")
    import os
    os.environ["DEVICE_BACKEND"] = "gateway"
    os.environ["GATEWAY_URL"] = mock_url
    os.environ["GATEWAY_TIMEOUT"] = "30"
    # Clear any auth token for local test
    os.environ["AUTOMATION_API_TOKEN"] = ""

    # Import and start automation-server
    AUTO_PORT = 18766
    import uvicorn

    # We need to reimport main to pick up the gateway backend
    # But since DEVICE_BACKEND is read at import time, we need to do this
    # before importing main.py
    if "main" in sys.modules:
        del sys.modules["main"]

    auto_thread = threading.Thread(
        target=lambda: uvicorn.run(
            "main:app", host="127.0.0.1", port=AUTO_PORT,
            log_level="warning",
        ),
        daemon=True,
    )
    auto_thread.start()
    time.sleep(1.5)  # wait for server to start

    auto_url = f"http://127.0.0.1:{AUTO_PORT}"
    print(f"   Automation-server ready at {auto_url}")

    try:
        test_automation_server_routes(auto_url)
    except Exception as exc:
        print(f"\n  FAIL Automation-server route test failed: {exc}")
        import traceback
        traceback.print_exc()
        failed += 1

    # Summary
    print("\n" + "=" * 64)
    if failed == 0:
        print("  PASS ALL TESTS PASSED")
    else:
        print(f"  [WARN]  {failed} test(s) FAILED")
    print("=" * 64)

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
