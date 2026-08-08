"""Client for the device gateway (automation-server /device/* contract).

This is the ONLY module through which the AI side touches a device. It speaks
the REST contract documented in automation-server/main.py; whether the far end
is the built-in AAOS simulator or the team's real automation server driving
AAOS over ADB on VDP/CarSky is invisible here - switch AUTOMATION_SERVER_URL
and everything above this line keeps working.
"""
from __future__ import annotations

import base64
import io
import time
from typing import Any

import httpx
from PIL import Image

from shared import config as cfg


class DeviceError(RuntimeError):
    """Gateway unreachable or returned an error - surfaced into the run log."""


class DeviceClient:
    # default matches the gateway's worst case on a slow real device (screencap
    # exec-out + /sdcard fallback + long swipes), not the sim's happy path
    def __init__(self, base_url: str | None = None, timeout: float = 60.0) -> None:
        self.base = (base_url or cfg.AUTOMATION_SERVER_URL).rstrip("/")
        headers = {}
        if cfg.AUTOMATION_API_TOKEN:
            headers["Authorization"] = f"Bearer {cfg.AUTOMATION_API_TOKEN}"
        self._client = httpx.Client(timeout=timeout, headers=headers)

    def close(self) -> None:
        self._client.close()

    # ---- plumbing ---------------------------------------------------------

    def _get(self, path: str, **params: Any) -> dict[str, Any]:
        try:
            r = self._client.get(f"{self.base}{path}", params=params or None)
            r.raise_for_status()
            return r.json()
        except httpx.HTTPError as exc:
            raise DeviceError(f"GET {path} failed: {exc}") from exc

    def _post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            r = self._client.post(f"{self.base}{path}", json=body or {})
            r.raise_for_status()
            return r.json()
        except httpx.HTTPError as exc:
            raise DeviceError(f"POST {path} failed: {exc}") from exc

    # ---- observation ------------------------------------------------------

    def state(self) -> dict[str, Any]:
        return self._get("/device/state")

    def screenshot(self) -> Image.Image:
        data = self._get("/device/screenshot")
        raw = base64.b64decode(data["image_b64"])
        return Image.open(io.BytesIO(raw)).convert("RGB")

    def elements(self) -> list[dict[str, Any]]:
        """Ground-truth accessibility oracle (uiautomator on a real device).
        For auto-labeling and dev fallback only - never the primary vision path."""
        return self._get("/device/elements").get("elements", [])

    def events(self, limit: int = 50) -> list[dict[str, Any]]:
        return self._get("/device/events", limit=limit).get("events", [])

    # ---- control ----------------------------------------------------------

    def tap(self, x: int, y: int) -> dict[str, Any]:
        return self._post("/device/tap", {"x": int(x), "y": int(y)})

    def swipe(self, x1: int, y1: int, x2: int, y2: int,
              duration_ms: int = 300) -> dict[str, Any]:
        return self._post("/device/swipe", {"x1": int(x1), "y1": int(y1),
                                            "x2": int(x2), "y2": int(y2),
                                            "duration_ms": int(duration_ms)})

    def input_text(self, text: str) -> dict[str, Any]:
        return self._post("/device/text", {"text": text})

    # ---- vehicle signals (VHAL) -------------------------------------------

    def vhal_get(self, prop: str, area: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"prop": prop}
        if area:
            params["area"] = area
        return self._get("/device/vhal", **params)

    def vhal_all(self) -> dict[str, Any]:
        return self._get("/device/vhal/all").get("vhal", {})

    def vhal_set(self, prop: str, value: Any, area: str | None = None) -> dict[str, Any]:
        return self._post("/device/vhal", {"prop": prop, "value": value, "area": area})

    # ---- adaptability triggers (demo hooks) --------------------------------

    def set_theme(self, theme: str) -> dict[str, Any]:
        return self._post("/device/theme", {"theme": theme})

    def set_layout(self, mode: str) -> dict[str, Any]:
        return self._post("/device/layout", {"mode": mode})

    def reset(self) -> dict[str, Any]:
        return self._post("/device/reset")

    # ---- stability --------------------------------------------------------

    def wait_settled(self, settle_ms: int, max_wait_ms: int = 2000) -> None:
        """Wait for the UI to stop changing: poll screenshots until two
        consecutive frames are NEARLY identical (small pixel-diff tolerance,
        not byte equality - a ticking clock or blinking cursor must not make
        every step pay the full timeout), bounded by max_wait_ms."""
        import numpy as np

        deadline = time.monotonic() + max_wait_ms / 1000
        prev = None
        while time.monotonic() < deadline:
            time.sleep(settle_ms / 1000)
            cur = np.asarray(self.screenshot().convert("L"), dtype=np.int16)
            if prev is not None and prev.shape == cur.shape:
                changed = float((np.abs(cur - prev) > 12).mean())
                if changed < 0.001:
                    return
            prev = cur
