"""CarSky Gateway Device — same interface as AdbDevice/SimAAOS, backed by HTTP.

Talks to the AiVL Automation Test Server REST API deployed on CarSky cloud,
which handles all low-level ADB + CAN Bus + Zenoh communication.  From the
automation-server's point of view this is just another device backend:
switch with DEVICE_BACKEND=gateway.

API contract (AiVL Automation Server endpoints consumed):

    POST /api/android/tap             {x, y}
    POST /api/android/swipe           {x1, y1, x2, y2}
    POST /api/android/text            {text}
    POST /api/android/reset           -
    GET  /api/android/screenshot      -> raw PNG (image/png)
    GET  /api/android/elements        -> {elements: [...]}
    POST /api/android/record/start    -> start screen recording
    POST /api/android/record/stop     -> stop recording + pull to container
    GET  /api/android/record/download -> video file download

    GET  /api/can/latest              -> all CAN signals {MsgName: {SigName: val}}
    GET  /api/can/{msg}/{sig}         -> single signal value
    POST /api/gpio/speed              {value}
    POST /api/gpio/rpm                {value}
    POST /api/gpio/ac                 {temp, ac_on}

    GET  /health                      -> {status, dbc_loaded, ...}

Env: GATEWAY_URL (default http://localhost:8080),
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

# CAN signal name -> internal prop name mapping for VHAL passthrough.
_PROP_TO_CAN: dict[str, tuple[str, str]] = {
    # prop_name -> (message_name, signal_name)
    "HVAC_TEMPERATURE_SET": ("ClimateData", "TargetTemp"),
    "HVAC_AC_ON":           ("ClimateData", "ACState"),
    "VEHICLE_SPEED":        ("VehicleData", "VehicleSpeed"),
    "ENGINE_RPM":           ("EngineData", "EngineRPM"),
}

# Reverse: (message, signal) -> prop_name
_CAN_TO_PROP: dict[tuple[str, str], str] = {v: k for k, v in _PROP_TO_CAN.items()}


class GatewayDevice:
    """Device backend that proxies to AiVL Automation Server on CarSky cloud.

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
            or os.getenv("GATEWAY_URL", "http://localhost:8080")
        ).rstrip("/")
        self._timeout = timeout or float(os.getenv("GATEWAY_TIMEOUT", "60"))
        self._client = httpx.Client(timeout=self._timeout)
        self.event_log: list[dict[str, Any]] = []
        self._size: tuple[int, int] | None = None
        log.info("GatewayDevice -> %s (timeout=%.0fs)", self.base_url, self._timeout)

    # ---- plumbing ----------------------------------------------------------

    def _get(self, path: str, **params: Any) -> httpx.Response:
        """GET helper - raises RuntimeError on transport/HTTP errors."""
        url = f"{self.base_url}{path}"
        try:
            r = self._client.get(url, params=params or None)
            r.raise_for_status()
            return r
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Gateway GET {path} failed: {exc}") from exc

    def _post(self, path: str, body: dict[str, Any] | None = None) -> httpx.Response:
        """POST helper - raises RuntimeError on transport/HTTP errors."""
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
        """Best-effort device reset (wake + home)."""
        try:
            self._post("/api/android/reset")
            self._log("system", "reset", "gateway: reset device")
        except RuntimeError as exc:
            self._log("system", "reset", f"gateway reset failed: {exc}")

    def info(self) -> dict[str, Any]:
        """Device info.  Derive from /health + screenshot dimensions."""
        try:
            health = self._get("/health").json()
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
            "dbc_loaded": health.get("dbc_loaded", False),
            "zenoh_connected": health.get("zenoh_connected", False),
            "adb_connected": health.get("adb_connected", False),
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
        r = self._get("/api/android/screenshot")
        png = r.content
        if not png or len(png) < 24:
            raise RuntimeError("Gateway returned empty/invalid screenshot")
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
            data = self._get("/api/android/elements").json()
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
        r = self._post("/api/android/tap", {"x": x, "y": y})
        self._log("ui", "tap", f"({x},{y})")
        data = r.json()
        return {"ok": data.get("status") == "ok"}

    def swipe(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        duration_ms: int = 300,
    ) -> dict[str, Any]:
        """Swipe from (x1,y1) to (x2,y2) via the gateway."""
        r = self._post("/api/android/swipe", {
            "x1": x1,
            "y1": y1,
            "x2": x2,
            "y2": y2,
        })
        self._log("ui", "swipe", f"({x1},{y1})->({x2},{y2})")
        data = r.json()
        return {"ok": data.get("status") == "ok"}

    def input_text(self, text: str) -> dict[str, Any]:
        """Input text via the gateway."""
        try:
            r = self._post("/api/android/text", {"text": text})
            self._log("ui", "input_text", f"{text!r}")
            data = r.json()
            return {"ok": data.get("status") == "ok"}
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}

    # ---- vehicle signals (CAN/Zenoh) passthrough ---------------------------

    def vhal_get(self, prop: str, area: str | None = None) -> dict[str, Any]:
        """Read a vehicle signal via the gateway CAN bus cache.

        The gateway exposes ``GET /api/can/latest`` which returns decoded
        CAN messages: ``{MessageName: {SignalName: value}, ...}``.
        """
        can_ref = _PROP_TO_CAN.get(prop)

        # Direct CAN path: prop is "MessageName/SignalName" or just the msg name
        if can_ref:
            msg_name, sig_name = can_ref
        elif "/" in prop:
            msg_name, sig_name = prop.split("/", 1)
        else:
            # Try to find it directly in the CAN data
            msg_name = prop
            sig_name = None

        try:
            data = self._get("/api/can/latest").json()

            # If data has a "data" key (empty cache response), extract it
            if "detail" in data and "data" in data:
                data = data["data"]

            if msg_name in data:
                msg_data = data[msg_name]
                if sig_name and sig_name in msg_data:
                    return {"ok": True, "prop": prop, "area": area,
                            "value": msg_data[sig_name]}
                elif sig_name is None:
                    # Return the entire message
                    return {"ok": True, "prop": prop, "area": area,
                            "value": msg_data}
                else:
                    return {"ok": False, "error":
                            f"Signal '{sig_name}' not found in '{msg_name}'"}
            else:
                # Try the specific signal endpoint
                if can_ref:
                    try:
                        sig_data = self._get(
                            f"/api/can/{msg_name}/{sig_name}"
                        ).json()
                        return {"ok": True, "prop": prop, "area": area,
                                "value": sig_data.get("value")}
                    except RuntimeError:
                        pass
                return {"ok": False,
                        "error": f"Message '{msg_name}' not found in CAN cache"}
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}

    def vhal_all(self) -> dict[str, Any]:
        """Read all available vehicle signals from gateway CAN cache."""
        try:
            data = self._get("/api/can/latest").json()
            # If data has a "data" key (empty cache response), extract it
            if "detail" in data and "data" in data:
                data = data["data"]

            out: dict[str, Any] = {}
            # Flatten CAN data: "MessageName.SignalName" -> value
            for msg_name, signals in data.items():
                if isinstance(signals, dict):
                    for sig_name, value in signals.items():
                        # Also map to internal prop names if known
                        prop = _CAN_TO_PROP.get((msg_name, sig_name))
                        if prop:
                            out[prop] = value
                        out[f"{msg_name}.{sig_name}"] = value
            return out
        except RuntimeError:
            return {}

    def vhal_set(
        self, prop: str, value: Any, area: str | None = None,
    ) -> dict[str, Any]:
        """Inject a vehicle signal via the gateway GPIO/Zenoh endpoints.

        Routes by prop name:
            VEHICLE_SPEED / speed-related   -> POST /api/gpio/speed
            ENGINE_RPM / rpm-related        -> POST /api/gpio/rpm
            HVAC_TEMPERATURE_SET + AC       -> POST /api/gpio/ac
            HVAC_TEMPERATURE_SET alone      -> POST /api/gpio/ac (ac_on=1)
        """
        try:
            prop_upper = prop.upper().replace(".", "_")

            if prop_upper in ("VEHICLE_SPEED", "VEHICLEDATA_VEHICLESPEED"):
                r = self._post("/api/gpio/speed", {"value": float(value)})
            elif prop_upper in ("ENGINE_RPM", "ENGINEDATA_ENGINERPM"):
                r = self._post("/api/gpio/rpm", {"value": float(value)})
            elif prop_upper in ("HVAC_TEMPERATURE_SET", "CLIMATEDATA_TARGETTEMP"):
                r = self._post("/api/gpio/ac", {
                    "temp": float(value),
                    "ac_on": 1,
                })
            elif prop_upper in ("HVAC_AC_ON", "CLIMATEDATA_ACSTATE"):
                r = self._post("/api/gpio/ac", {
                    "temp": 22.0,  # default
                    "ac_on": int(value),
                })
            else:
                # Fallback: try speed endpoint as generic signal
                r = self._post("/api/gpio/speed", {"value": float(value)})

            data = r.json()
            ok = data.get("published", False)
            self._log("vhal", "inject", f"{prop}[{area}] = {value}")
            return {"ok": ok, "prop": prop, "area": area, "value": value}
        except (RuntimeError, ValueError, TypeError) as exc:
            return {"ok": False, "error": str(exc)}

    # ---- adaptability triggers (stubs) -------------------------------------

    def set_theme(self, theme: str) -> dict[str, Any]:
        """Theme switching - not available from the current gateway API."""
        self._log("system", "theme_stub", f"not available: {theme}")
        return {
            "ok": False,
            "error": "set_theme not supported by gateway API",
        }

    def set_layout(self, mode: str) -> dict[str, Any]:
        """Layout switching - not available (simulator-only demo hook)."""
        return {"ok": False, "error": "layout shift is not supported by gateway"}

    # ---- screen recording (passthrough) ------------------------------------

    def start_recording(self) -> dict[str, Any]:
        """Start screen recording on the device via the gateway."""
        try:
            r = self._post("/api/android/record/start")
            data = r.json()
            self._log("recording", "start", f"pid={data.get('pid', '?')}")
            return {"ok": data.get("status") == "recording_started"}
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}

    def stop_recording(self) -> bytes:
        """Stop recording and download the video file from the gateway.

        AiVL API flow: POST /api/android/record/stop -> GET /api/android/record/download
        Returns raw video bytes (MP4).
        """
        try:
            # Step 1: Stop recording and pull to container
            self._post("/api/android/record/stop")
            # Step 2: Download the pulled file
            r = self._get("/api/android/record/download")
            self._log("recording", "stop", f"{len(r.content)} bytes downloaded")
            return r.content
        except RuntimeError as exc:
            self._log("recording", "stop_failed", str(exc))
            return b""


# ---- PNG dimension parser --------------------------------------------------

def _png_dimensions(data: bytes) -> tuple[int, int]:
    """Parse width x height from a PNG file's IHDR chunk (bytes 16-23)."""
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return 1280, 800
    w = struct.unpack(">I", data[16:20])[0]
    h = struct.unpack(">I", data[20:24])[0]
    return w, h
