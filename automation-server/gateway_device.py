"""CarSky Gateway Device — same interface as AdbDevice/SimAAOS, backed by HTTP.

Talks to the ai-test-gateway REST API deployed on CarSky cloud, which handles
all low-level ADB + KUKSA communication.  From the automation-server's point of
view this is just another device backend: switch with DEVICE_BACKEND=gateway.

API contract (ai-test-gateway endpoints consumed):

    POST /api/v1/android/touch          {x, y}
    POST /api/v1/android/swipe          {start_x,start_y,end_x,end_y,duration_ms}
    GET  /api/v1/android/screenshot     -> raw PNG (image/png)
    POST /api/v1/android/record/start   -> start screen recording
    POST /api/v1/android/record/stop-and-download -> video stream
    POST /api/v1/can/set-signal         {signal_path, value}
    POST /api/v1/lin/set-hvac-temp      {temperature}
    GET  /api/v1/vehicle/telemetry      -> {speed_kmh, hvac_temp_degc}
    GET  /healthz                       -> {status, service}

Missing from the gateway (stubs below - request from automation team if needed):
    input_text, elements, device/state, device/reset, device/theme, device/events,
    per-prop VHAL get/set.

Env: GATEWAY_URL (default http://localhost:8000),
     GATEWAY_TIMEOUT (default 60s).
"""
from __future__ import annotations

import base64
import io
import logging
import os
import struct
import time
from typing import Any

import httpx

log = logging.getLogger("gateway-device")

# VSS path ↔ internal prop name mapping for VHAL passthrough.
# The gateway speaks VSS paths (Vehicle.Speed, Vehicle.Cabin.HVAC...);
# the automation-server device interface speaks short prop names
# (HVAC_TEMPERATURE_SET, HVAC_AC_ON, ...).  This table bridges them.
_PROP_TO_VSS: dict[str, str] = {
    "HVAC_TEMPERATURE_SET": "Vehicle.Cabin.HVAC.Station.Row1.Driver.Temperature",
}
_VSS_TO_PROP: dict[str, str] = {v: k for k, v in _PROP_TO_VSS.items()}

# The telemetry endpoint returns a flat dict; map VSS paths to the keys:
_TELEMETRY_KEYS: dict[str, str] = {
    "Vehicle.Speed": "speed_kmh",
    "Vehicle.Cabin.HVAC.Station.Row1.Driver.Temperature": "hvac_temp_degc",
}


class GatewayDevice:
    """Device backend that proxies to ai-test-gateway on CarSky cloud.

    Implements the same public interface as ``AdbDevice`` and ``SimAAOS`` so
    the ``/device/*`` routes in automation-server/main.py work unchanged.
    """

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float | None = None,
    ) -> None:
        self.base_url = (
            base_url
            or os.getenv("GATEWAY_URL", "http://localhost:8000")
        ).rstrip("/")
        self._timeout = timeout or float(os.getenv("GATEWAY_TIMEOUT", "60"))
        self._client = httpx.Client(timeout=self._timeout)
        self.event_log: list[dict[str, Any]] = []
        self._size: tuple[int, int] | None = None
        log.info("GatewayDevice → %s (timeout=%.0fs)", self.base_url, self._timeout)

    # ---- plumbing ----------------------------------------------------------

    def _get(self, path: str, **params: Any) -> httpx.Response:
        """GET helper — raises RuntimeError on transport/HTTP errors."""
        url = f"{self.base_url}{path}"
        try:
            r = self._client.get(url, params=params or None)
            r.raise_for_status()
            return r
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Gateway GET {path} failed: {exc}") from exc

    def _post(self, path: str, body: dict[str, Any] | None = None) -> httpx.Response:
        """POST helper — raises RuntimeError on transport/HTTP errors."""
        url = f"{self.base_url}{path}"
        try:
            r = self._client.post(url, json=body or {})
            r.raise_for_status()
            return r
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Gateway POST {path} failed: {exc}") from exc

    def _log(self, source: str, event: str, detail: str) -> None:
        self.event_log.append({
            "ts": round(time.time(), 3),
            "source": source,
            "event": event,
            "detail": detail,
        })
        if len(self.event_log) > 500:
            del self.event_log[:100]

    # ---- lifecycle ---------------------------------------------------------

    def reset(self) -> None:
        """Best-effort device reset."""
        try:
            self._post("/api/v1/android/reset")
            self._log("system", "reset", "gateway: reset device")
        except RuntimeError as exc:
            self._log("system", "reset", f"gateway reset failed: {exc}")

    def info(self) -> dict[str, Any]:
        """Device info.  Derive from healthz + screenshot dimensions."""
        try:
            health = self._get("/healthz").json()
        except RuntimeError:
            health = {}
        w, h = self._screen_size()
        return {
            "backend": "gateway",
            "width": w,
            "height": h,
            "theme": "unknown",
            "layout": "n/a",
            "gateway_status": health.get("status", "unknown"),
            "gateway_service": health.get("service", "unknown"),
        }

    def _screen_size(self) -> tuple[int, int]:
        """Get screen dimensions from a real screenshot PNG header."""
        if self._size is not None:
            return self._size
        try:
            png, w, h = self.screenshot()
            self._size = (w, h)
            return self._size
        except RuntimeError:
            return (1280, 800)  # sensible AAOS default

    # ---- observation -------------------------------------------------------

    def screenshot(self) -> tuple[bytes, int, int]:
        """Capture screenshot from the gateway (raw PNG bytes + dimensions)."""
        r = self._get("/api/v1/android/screenshot")
        png = r.content
        if not png or len(png) < 24:
            raise RuntimeError("Gateway returned empty/invalid screenshot")
        # Parse PNG IHDR to get width × height (bytes 16-23)
        w, h = _png_dimensions(png)
        return png, w, h

    def screenshot_b64(self) -> dict[str, Any]:
        """Screenshot as base64 (the format the /device/screenshot route returns)."""
        raw, w, h = self.screenshot()
        return {
            "image_b64": base64.b64encode(raw).decode(),
            "width": w,
            "height": h,
            "format": "png",
            "ts": time.time(),
        }

    def elements(self) -> list[dict[str, Any]]:
        """UI element tree from the gateway."""
        try:
            data = self._get("/api/v1/android/elements").json()
            els = data.get("elements", [])
            self._log("ui", "elements", f"gateway: fetched {len(els)} elements")
            return els
        except RuntimeError as exc:
            self._log("ui", "elements", f"gateway fetch failed: {exc}")
            return []

    def events(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.event_log[-limit:]

    # ---- control -----------------------------------------------------------

    def tap(self, x: int, y: int) -> dict[str, Any]:
        """Tap at (x, y) via the gateway."""
        r = self._post("/api/v1/android/touch", {"x": x, "y": y})
        self._log("ui", "tap", f"({x},{y})")
        data = r.json()
        return {"ok": data.get("status") == "success"}

    def swipe(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        duration_ms: int = 300,
    ) -> dict[str, Any]:
        """Swipe from (x1,y1) to (x2,y2) via the gateway."""
        r = self._post("/api/v1/android/swipe", {
            "start_x": x1,
            "start_y": y1,
            "end_x": x2,
            "end_y": y2,
            "duration_ms": duration_ms,
        })
        self._log("ui", "swipe", f"({x1},{y1})->({x2},{y2})")
        data = r.json()
        return {"ok": data.get("status") == "success"}

    def input_text(self, text: str) -> dict[str, Any]:
        """Input text via the gateway."""
        try:
            r = self._post("/api/v1/android/text", {"text": text})
            self._log("ui", "input_text", f"{text!r}")
            data = r.json()
            return {"ok": data.get("status") == "success"}
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}

    # ---- vehicle signals (VHAL) passthrough --------------------------------

    def vhal_get(self, prop: str, area: str | None = None) -> dict[str, Any]:
        """Read a vehicle signal via the gateway telemetry endpoint.

        The gateway only exposes ``GET /api/v1/vehicle/telemetry`` which
        returns ``{speed_kmh, hvac_temp_degc}``.  We map from prop names
        to the fields in that response.
        """
        vss = _PROP_TO_VSS.get(prop)
        telemetry_key = _TELEMETRY_KEYS.get(vss or "")
        # Also try direct prop name match (e.g. "Vehicle.Speed")
        if not telemetry_key:
            telemetry_key = _TELEMETRY_KEYS.get(prop)

        if not telemetry_key:
            return {
                "ok": False,
                "error": f"prop {prop!r} has no telemetry mapping "
                         "in the gateway API",
            }
        try:
            data = self._get("/api/v1/vehicle/telemetry").json()
            value = data.get(telemetry_key)
            return {"ok": value is not None, "prop": prop, "area": area, "value": value}
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}

    def vhal_all(self) -> dict[str, Any]:
        """Read all available vehicle signals from gateway telemetry."""
        try:
            data = self._get("/api/v1/vehicle/telemetry").json()
            out: dict[str, Any] = {}
            if data.get("speed_kmh") is not None:
                out["Vehicle.Speed"] = data["speed_kmh"]
            if data.get("hvac_temp_degc") is not None:
                out["HVAC_TEMPERATURE_SET:left"] = data["hvac_temp_degc"]
            return out
        except RuntimeError:
            return {}

    def vhal_set(
        self, prop: str, value: Any, area: str | None = None,
    ) -> dict[str, Any]:
        """Inject a vehicle signal via the gateway CAN/LIN endpoints.

        Routes:
            HVAC temperature props → POST /api/v1/lin/set-hvac-temp
            Everything else        → POST /api/v1/can/set-signal
        """
        try:
            if prop == "HVAC_TEMPERATURE_SET":
                r = self._post("/api/v1/lin/set-hvac-temp", {
                    "temperature": float(value),
                })
                data = r.json()
                ok = data.get("status") == "success"
                self._log("vhal", "inject",
                          f"{prop}[{area}] = {value} via lin/set-hvac-temp")
                return {"ok": ok, "prop": prop, "area": area, "value": value}

            # Generic CAN signal: map prop to VSS path
            vss = _PROP_TO_VSS.get(prop, prop)
            r = self._post("/api/v1/can/set-signal", {
                "signal_path": vss,
                "value": float(value),
            })
            data = r.json()
            ok = data.get("status") == "success"
            self._log("vhal", "inject",
                      f"{prop}[{area}] = {value} via can/set-signal")
            return {"ok": ok, "prop": prop, "area": area, "value": value}
        except (RuntimeError, ValueError, TypeError) as exc:
            return {"ok": False, "error": str(exc)}

    # ---- adaptability triggers (stubs) -------------------------------------

    def set_theme(self, theme: str) -> dict[str, Any]:
        """Theme switching — not available from the current gateway API."""
        self._log("system", "theme_stub", f"not available: {theme}")
        return {
            "ok": False,
            "error": "set_theme not supported by gateway API",
        }

    def set_layout(self, mode: str) -> dict[str, Any]:
        """Layout switching — not available (simulator-only demo hook)."""
        return {"ok": False, "error": "layout shift is not supported by gateway"}

    # ---- screen recording (passthrough) ------------------------------------

    def start_recording(self) -> dict[str, Any]:
        """Start screen recording on the device via the gateway."""
        try:
            r = self._post("/api/v1/android/record/start")
            data = r.json()
            self._log("recording", "start", data.get("message", "started"))
            return {"ok": data.get("status") == "success"}
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}

    def stop_recording(self) -> bytes:
        """Stop recording and download the video file from the gateway.

        Returns raw video bytes (MP4).
        """
        try:
            r = self._post("/api/v1/android/record/stop-and-download")
            self._log("recording", "stop", f"{len(r.content)} bytes downloaded")
            return r.content
        except RuntimeError as exc:
            self._log("recording", "stop_failed", str(exc))
            return b""


# ---- PNG dimension parser --------------------------------------------------

def _png_dimensions(data: bytes) -> tuple[int, int]:
    """Parse width × height from a PNG file's IHDR chunk (bytes 16–23)."""
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        # Not a valid PNG — fall back to a sensible AAOS default
        return 1280, 800
    w = struct.unpack(">I", data[16:20])[0]
    h = struct.unpack(">I", data[20:24])[0]
    return w, h
