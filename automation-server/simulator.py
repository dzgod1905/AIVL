"""SimAAOS - a self-contained Android-Automotive-style IVI simulator.

Why this exists: the Vision UI Navigation Agent (challenge #7) needs a target
HMI to observe and control. On the VDP/CarSky platform that target is a real
AAOS image driven over ADB; for local development, CI and offline demos this
module provides a faithful stand-in with the SAME device interface:

    screenshot() -> PNG bytes          (what the agent SEES - vision input)
    tap/swipe/input_text               (what the agent DOES - adb equivalents)
    elements()                         (ground-truth "accessibility tree" -
                                        the auto-label oracle, NOT the vision path)
    vhal_get/vhal_set                  (vehicle signal layer - cross verification)
    set_theme/set_layout               (adaptability triggers for self-healing demos)

Design notes:
- ONE source of truth: `_layout()` builds the visible element list for the
  current state; `render()` draws exactly those elements and `tap()` hit-tests
  them. UI, oracle labels and behavior can never drift apart.
- State mutations happen through `_on_tap()` (UI path) or `vhal_set()` (signal
  path) and both append to `event_log`, so the Verifier agent can cross-check
  "UI action -> signal changed" and "signal injected -> UI changed" (the
  automotive cross-vertical bonus in the challenge brief).
- Rendering is pure Pillow; no display, no GPU, works headless in Docker.
"""
from __future__ import annotations

import base64
import io
import threading
import time
from typing import Any

from PIL import Image, ImageDraw, ImageFont

W, H = 1280, 800            # landscape IVI resolution
STATUS_H = 48               # top status bar
NAV_H = 90                  # bottom navigation bar
NAV_Y = H - NAV_H

# theme palettes (day / night). Self-healing demos flip these mid-run.
PALETTES = {
    "day": {
        "bg": "#EEF1F6", "card": "#FFFFFF", "text": "#1A1D21", "muted": "#6B7280",
        "accent": "#0B5FFF", "on": "#0B5FFF", "off": "#9CA3AF", "bar": "#FFFFFF",
        "danger": "#DC2626",
    },
    "night": {
        "bg": "#0E1116", "card": "#1A1F27", "text": "#E8EAED", "muted": "#9AA0A6",
        "accent": "#4D8DFF", "on": "#4D8DFF", "off": "#4B5563", "bar": "#12161C",
        "danger": "#F87171",
    },
}

_FONT_CANDIDATES = [
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
]


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size)  # Pillow >= 10
    except TypeError:
        return ImageFont.load_default()


TRACKS = [
    ("Bohemian Rhapsody", "Queen"),
    ("Hotel California", "Eagles"),
    ("Shape of You", "Ed Sheeran"),
    ("Blinding Lights", "The Weeknd"),
    ("Imagine", "John Lennon"),
    ("Someone Like You", "Adele"),
]

RECENT_DESTS = ["FPT Tower", "Noi Bai Airport", "Hanoi Opera House"]

DEFAULT_VHAL: dict[str, Any] = {
    "HVAC_TEMPERATURE_SET:left": 22.0,
    "HVAC_TEMPERATURE_SET:right": 22.0,
    "HVAC_AC_ON": False,
    "HVAC_AUTO_ON": False,
    "HVAC_FAN_SPEED": 2,          # 0..5
    "BLUETOOTH_ENABLED": False,
    "WIFI_ENABLED": True,
    "NIGHT_MODE": False,
    "MEDIA_PLAYING": False,
    "MEDIA_TRACK_INDEX": 0,
    "NAV_DESTINATION": "",
    "AUDIO_VOLUME": 7,            # 0..10
}


class SimAAOS:
    """In-memory AAOS-style HMI with deterministic behavior."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.reset()

    # ---- lifecycle --------------------------------------------------------

    def reset(self) -> None:
        with self._lock:
            self.screen = "home"                  # home|climate|media|nav|settings
            self.layout = "default"               # default|shifted (self-healing demo)
            self.vhal: dict[str, Any] = dict(DEFAULT_VHAL)
            self.nav_query = ""
            self.input_focused = False
            self.media_scroll = 0                 # first visible track index
            self.event_log: list[dict[str, Any]] = []
            self._log("system", "reset", "state restored to defaults")

    def info(self) -> dict[str, Any]:
        with self._lock:
            return {
                "backend": "sim",
                "width": W, "height": H,
                "screen": self.screen,
                "theme": self.theme,
                "layout": self.layout,
            }

    @property
    def theme(self) -> str:
        return "night" if self.vhal.get("NIGHT_MODE") else "day"

    def _log(self, source: str, event: str, detail: str) -> None:
        self.event_log.append(
            {"ts": round(time.time(), 3), "source": source, "event": event, "detail": detail})
        if len(self.event_log) > 500:
            del self.event_log[:100]

    # ---- layout: the single source of truth -------------------------------

    def _layout(self) -> list[dict[str, Any]]:
        """Visible elements for the current state.

        Element schema (shared with the vision pipeline and the auto-labeler):
            { id, type, text, bbox=[x,y,w,h], state? }
        Types mirror the detector taxonomy: button, toggle, text, input,
        list_item, tab, icon.
        """
        with self._lock:
            els: list[dict[str, Any]] = []
            v = self.vhal

            # status bar (always on top)
            els.append(_el("statusbar_time", "text", time.strftime("%H:%M"), 24, 8, 90, 32))
            els.append(_el("statusbar_temp", "text",
                           f"{v['HVAC_TEMPERATURE_SET:left']:.1f}\u00b0", W - 130, 8, 106, 32))
            if v["BLUETOOTH_ENABLED"]:
                els.append(_el("statusbar_bt", "icon", "BT", W - 210, 8, 60, 32))

            # bottom navigation bar. "shifted" reverses the order - a layout
            # change that breaks coordinate scripts but not vision re-detection.
            tabs = [("nav_home", "Home"), ("nav_climate", "Climate"),
                    ("nav_media", "Media"), ("nav_nav", "Navigation"),
                    ("nav_settings", "Settings")]
            if self.layout == "shifted":
                tabs = tabs[::-1]
            slot_w = W // len(tabs)
            for i, (tid, label) in enumerate(tabs):
                els.append(_el(tid, "tab", label, i * slot_w + (slot_w - 168) // 2,
                               NAV_Y + 12, 168, 66,
                               state="selected" if tid == f"nav_{self.screen}" else None))

            off = 40 if self.layout == "shifted" else 0  # content shift (adaptability)

            if self.screen == "home":
                els.append(_el("home_clock", "text", time.strftime("%H:%M"), 90 + off, 120, 300, 90))
                els.append(_el("home_date", "text", time.strftime("%a %d/%m/%Y"), 96 + off, 220, 300, 40))
                cards = [("card_climate", "Climate"), ("card_media", "Media"),
                         ("card_nav", "Navigation"), ("card_settings", "Settings")]
                for i, (cid, label) in enumerate(cards):
                    x = 90 + (i % 2) * 300 + off
                    y = 330 + (i // 2) * 160
                    els.append(_el(cid, "button", label, x, y, 260, 120))
                track = TRACKS[v["MEDIA_TRACK_INDEX"]]
                els.append(_el("home_now_playing", "text",
                               ("Playing: " if v["MEDIA_PLAYING"] else "Paused: ") + track[0],
                               760 + off, 330, 420, 60))

            elif self.screen == "climate":
                # left seat temperature cluster
                els.append(_el("temp_left_down", "button", "-", 80 + off, 200, 96, 96))
                els.append(_el("temp_left_value", "text",
                               f"{v['HVAC_TEMPERATURE_SET:left']:.1f}", 190 + off, 200, 170, 96))
                els.append(_el("temp_left_up", "button", "+", 374 + off, 200, 96, 96))
                els.append(_el("temp_left_label", "text", "Driver", 190 + off, 310, 170, 36))
                # right seat temperature cluster
                els.append(_el("temp_right_down", "button", "-", 790 + off, 200, 96, 96))
                els.append(_el("temp_right_value", "text",
                               f"{v['HVAC_TEMPERATURE_SET:right']:.1f}", 900 + off, 200, 170, 96))
                els.append(_el("temp_right_up", "button", "+", 1084 + off, 200, 96, 96))
                els.append(_el("temp_right_label", "text", "Passenger", 900 + off, 310, 170, 36))
                # center toggles + fan
                els.append(_el("ac_toggle", "toggle", "AC", 520 + off, 420, 150, 72,
                               state="on" if v["HVAC_AC_ON"] else "off"))
                els.append(_el("auto_toggle", "toggle", "AUTO", 700 + off, 420, 150, 72,
                               state="on" if v["HVAC_AUTO_ON"] else "off"))
                els.append(_el("fan_down", "button", "-", 470 + off, 540, 84, 84))
                els.append(_el("fan_value", "text", f"Fan {v['HVAC_FAN_SPEED']}", 570 + off, 540, 220, 84))
                els.append(_el("fan_up", "button", "+", 806 + off, 540, 84, 84))

            elif self.screen == "media":
                track = TRACKS[v["MEDIA_TRACK_INDEX"]]
                els.append(_el("media_title", "text", track[0], 90 + off, 120, 560, 60))
                els.append(_el("media_artist", "text", track[1], 90 + off, 190, 560, 40))
                els.append(_el("media_prev", "button", "<<", 160 + off, 300, 110, 90))
                els.append(_el("media_play_pause", "button",
                               "||" if v["MEDIA_PLAYING"] else ">", 310 + off, 300, 110, 90))
                els.append(_el("media_next", "button", ">>", 460 + off, 300, 110, 90))
                els.append(_el("media_state", "text",
                               "Now Playing" if v["MEDIA_PLAYING"] else "Paused",
                               160 + off, 420, 410, 40))
                # scrollable track list (4 rows visible; swipe up/down scrolls)
                visible = TRACKS[self.media_scroll:self.media_scroll + 4]
                for i, (name, artist) in enumerate(visible):
                    idx = self.media_scroll + i
                    els.append(_el(f"track_{idx}", "list_item", f"{name} - {artist}",
                                   700 + off, 130 + i * 120, 500, 100,
                                   state="selected" if idx == v["MEDIA_TRACK_INDEX"] else None))

            elif self.screen == "settings":
                rows = [
                    ("bluetooth_toggle", "Bluetooth", "on" if v["BLUETOOTH_ENABLED"] else "off"),
                    ("wifi_toggle", "Wi-Fi", "on" if v["WIFI_ENABLED"] else "off"),
                    ("dark_mode_toggle", "Dark Mode", "on" if v["NIGHT_MODE"] else "off"),
                ]
                for i, (rid, label, state) in enumerate(rows):
                    y = 140 + i * 130
                    els.append(_el(f"{rid}_label", "text", label, 110 + off, y + 26, 300, 48))
                    els.append(_el(rid, "toggle", label, 950 + off, y + 16, 150, 68, state=state))
                els.append(_el("volume_label", "text", "Volume", 110 + off, 530, 300, 48))
                els.append(_el("volume_down", "button", "-", 800 + off, 516, 84, 76))
                els.append(_el("volume_value", "text", str(v["AUDIO_VOLUME"]), 900 + off, 516, 100, 76))
                els.append(_el("volume_up", "button", "+", 1016 + off, 516, 84, 76))

            elif self.screen == "nav":
                placeholder = self.nav_query or "Enter destination"
                els.append(_el("nav_search_input", "input", placeholder,
                               90 + off, 130, 760, 84,
                               state="focused" if self.input_focused else None))
                els.append(_el("nav_go", "button", "Go", 880 + off, 130, 150, 84))
                if v["NAV_DESTINATION"]:
                    els.append(_el("nav_route_banner", "text",
                                   f"Routing to {v['NAV_DESTINATION']}", 90 + off, 250, 900, 60))
                for i, dest in enumerate(RECENT_DESTS):
                    els.append(_el(f"nav_recent_{i}", "list_item", dest,
                                   90 + off, 340 + i * 110, 700, 92))
            return els

    # ---- observation ------------------------------------------------------

    def elements(self) -> list[dict[str, Any]]:
        return self._layout()

    def screenshot(self) -> tuple[bytes, int, int]:
        img = self.render()
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue(), W, H

    def screenshot_b64(self) -> dict[str, Any]:
        raw, w, h = self.screenshot()
        return {"image_b64": base64.b64encode(raw).decode(), "width": w, "height": h,
                "format": "png", "ts": time.time()}

    def render(self) -> Image.Image:
        with self._lock:
            p = PALETTES[self.theme]
            img = Image.new("RGB", (W, H), p["bg"])
            d = ImageDraw.Draw(img)
            # chrome: status bar + nav bar backgrounds
            d.rectangle([0, 0, W, STATUS_H], fill=p["bar"])
            d.rectangle([0, NAV_Y, W, H], fill=p["bar"])
            d.line([0, STATUS_H, W, STATUS_H], fill=p["off"], width=1)
            d.line([0, NAV_Y, W, NAV_Y], fill=p["off"], width=1)
            # screen title
            title = {"home": "Home", "climate": "Climate Control", "media": "Media",
                     "settings": "Settings", "nav": "Navigation"}[self.screen]
            d.text((90, 64), title, font=_font(30), fill=p["muted"])

            for el in self._layout():
                self._draw_element(d, el, p)
            return img

    def _draw_element(self, d: ImageDraw.ImageDraw, el: dict[str, Any], p: dict[str, str]) -> None:
        x, y, w, h = el["bbox"]
        etype, text, state = el["type"], el["text"], el.get("state")
        big, mid, small = _font(44), _font(28), _font(22)

        if etype == "button":
            d.rounded_rectangle([x, y, x + w, y + h], radius=16, fill=p["card"],
                                outline=p["accent"], width=2)
            f = big if len(text) <= 2 else mid
            _center_text(d, text, f, x, y, w, h, p["accent"])
        elif etype == "toggle":
            on = state == "on"
            d.rounded_rectangle([x, y, x + w, y + h], radius=h // 2,
                                fill=p["on"] if on else p["off"])
            knob_x = x + w - h + 6 if on else x + 6
            d.ellipse([knob_x, y + 6, knob_x + h - 12, y + h - 6], fill="#FFFFFF")
            label = f"{text} {'ON' if on else 'OFF'}"
            d.text((x, y + h + 6), label, font=small,
                   fill=p["text"] if on else p["muted"])
        elif etype == "input":
            focused = state == "focused"
            d.rounded_rectangle([x, y, x + w, y + h], radius=12, fill=p["card"],
                                outline=p["accent"] if focused else p["off"],
                                width=3 if focused else 1)
            color = p["text"] if self.nav_query else p["muted"]
            d.text((x + 20, y + (h - 30) // 2), text, font=mid, fill=color)
        elif etype == "list_item":
            selected = state == "selected"
            d.rounded_rectangle([x, y, x + w, y + h], radius=12,
                                fill=p["card"], outline=p["accent"] if selected else p["off"],
                                width=3 if selected else 1)
            d.text((x + 20, y + (h - 30) // 2), text, font=mid, fill=p["text"])
        elif etype == "tab":
            selected = state == "selected"
            if selected:
                d.rounded_rectangle([x, y, x + w, y + h], radius=14, fill=p["accent"])
            _center_text(d, text, mid, x, y, w, h,
                         "#FFFFFF" if selected else p["muted"])
        elif etype == "icon":
            d.rounded_rectangle([x, y, x + w, y + h], radius=8, outline=p["accent"], width=2)
            _center_text(d, text, small, x, y, w, h, p["accent"])
        else:  # text
            is_value = el["id"].endswith("_value") or el["id"] in (
                "home_clock", "temp_left_value", "temp_right_value")
            f = big if is_value or el["id"] == "home_clock" else mid
            color = p["text"]
            if el["id"].startswith("statusbar") or el["id"].endswith("_label") \
                    or el["id"] in ("media_artist", "home_date", "media_state"):
                f, color = small, p["muted"]
            _center_text(d, text, f, x, y, w, h, color)

    # ---- control (the agent's "hands") ------------------------------------

    def tap(self, x: int, y: int) -> dict[str, Any]:
        with self._lock:
            hit = None
            for el in reversed(self._layout()):
                ex, ey, ew, eh = el["bbox"]
                if ex <= x <= ex + ew and ey <= y <= ey + eh:
                    hit = el
                    break
            if hit is None:
                self.input_focused = False
                self._log("ui", "tap_miss", f"({x},{y}) hit nothing")
                return {"ok": True, "hit": None}
            self._on_tap(hit["id"])
            self._log("ui", "tap", f"({x},{y}) -> {hit['id']}")
            return {"ok": True, "hit": hit["id"]}

    def _on_tap(self, eid: str) -> None:
        v = self.vhal
        if eid.startswith("nav_") and eid in (
                "nav_home", "nav_climate", "nav_media", "nav_nav", "nav_settings"):
            self.screen = {"nav_home": "home", "nav_climate": "climate",
                           "nav_media": "media", "nav_nav": "nav",
                           "nav_settings": "settings"}[eid]
            self.input_focused = False
        elif eid.startswith("card_"):
            self.screen = {"card_climate": "climate", "card_media": "media",
                           "card_nav": "nav", "card_settings": "settings"}[eid]
        elif eid == "temp_left_down":
            v["HVAC_TEMPERATURE_SET:left"] = max(16.0, v["HVAC_TEMPERATURE_SET:left"] - 0.5)
        elif eid == "temp_left_up":
            v["HVAC_TEMPERATURE_SET:left"] = min(30.0, v["HVAC_TEMPERATURE_SET:left"] + 0.5)
        elif eid == "temp_right_down":
            v["HVAC_TEMPERATURE_SET:right"] = max(16.0, v["HVAC_TEMPERATURE_SET:right"] - 0.5)
        elif eid == "temp_right_up":
            v["HVAC_TEMPERATURE_SET:right"] = min(30.0, v["HVAC_TEMPERATURE_SET:right"] + 0.5)
        elif eid == "ac_toggle":
            v["HVAC_AC_ON"] = not v["HVAC_AC_ON"]
        elif eid == "auto_toggle":
            v["HVAC_AUTO_ON"] = not v["HVAC_AUTO_ON"]
        elif eid == "fan_down":
            v["HVAC_FAN_SPEED"] = max(0, v["HVAC_FAN_SPEED"] - 1)
        elif eid == "fan_up":
            v["HVAC_FAN_SPEED"] = min(5, v["HVAC_FAN_SPEED"] + 1)
        elif eid == "media_play_pause":
            v["MEDIA_PLAYING"] = not v["MEDIA_PLAYING"]
        elif eid == "media_next":
            v["MEDIA_TRACK_INDEX"] = (v["MEDIA_TRACK_INDEX"] + 1) % len(TRACKS)
        elif eid == "media_prev":
            v["MEDIA_TRACK_INDEX"] = (v["MEDIA_TRACK_INDEX"] - 1) % len(TRACKS)
        elif eid.startswith("track_"):
            v["MEDIA_TRACK_INDEX"] = int(eid.split("_")[1])
            v["MEDIA_PLAYING"] = True
        elif eid == "bluetooth_toggle":
            v["BLUETOOTH_ENABLED"] = not v["BLUETOOTH_ENABLED"]
        elif eid == "wifi_toggle":
            v["WIFI_ENABLED"] = not v["WIFI_ENABLED"]
        elif eid == "dark_mode_toggle":
            v["NIGHT_MODE"] = not v["NIGHT_MODE"]
        elif eid == "volume_down":
            v["AUDIO_VOLUME"] = max(0, v["AUDIO_VOLUME"] - 1)
        elif eid == "volume_up":
            v["AUDIO_VOLUME"] = min(10, v["AUDIO_VOLUME"] + 1)
        elif eid == "nav_search_input":
            self.input_focused = True
        elif eid == "nav_go":
            if self.nav_query:
                v["NAV_DESTINATION"] = self.nav_query
        elif eid.startswith("nav_recent_"):
            dest = RECENT_DESTS[int(eid.split("_")[2])]
            self.nav_query = dest
            v["NAV_DESTINATION"] = dest

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> dict[str, Any]:
        with self._lock:
            dy = y2 - y1
            action = "noop"
            if self.screen == "media" and abs(dy) > 60:
                if dy < 0 and self.media_scroll < len(TRACKS) - 4:
                    self.media_scroll += 1
                    action = "scroll_down"
                elif dy > 0 and self.media_scroll > 0:
                    self.media_scroll -= 1
                    action = "scroll_up"
            self._log("ui", "swipe", f"({x1},{y1})->({x2},{y2}) {action}")
            return {"ok": True, "action": action}

    def input_text(self, text: str) -> dict[str, Any]:
        with self._lock:
            if self.screen == "nav" and self.input_focused:
                self.nav_query = text
                self._log("ui", "input_text", f"nav query = {text!r}")
                return {"ok": True, "target": "nav_search_input"}
            self._log("ui", "input_text_dropped", f"no focused field for {text!r}")
            return {"ok": False, "error": "no focused input field"}

    # ---- vehicle signal layer (VHAL) --------------------------------------

    def vhal_get(self, prop: str, area: str | None = None) -> dict[str, Any]:
        with self._lock:
            key = f"{prop}:{area}" if area else prop
            if key not in self.vhal:
                return {"ok": False, "error": f"unknown property {key}"}
            return {"ok": True, "prop": prop, "area": area, "value": self.vhal[key]}

    # valid ranges per property: an injected out-of-range value must be
    # rejected here, not crash every later render (TRACKS[99] -> IndexError
    # would 500 the whole gateway)
    _VHAL_RANGES: dict[str, tuple[float, float]] = {
        "HVAC_TEMPERATURE_SET:left": (16.0, 30.0),
        "HVAC_TEMPERATURE_SET:right": (16.0, 30.0),
        "HVAC_FAN_SPEED": (0, 5),
        "AUDIO_VOLUME": (0, 10),
        "MEDIA_TRACK_INDEX": (0, len(TRACKS) - 1),
    }

    def vhal_set(self, prop: str, value: Any, area: str | None = None) -> dict[str, Any]:
        """Inject a vehicle signal (the sim twin of
        `adb shell cmd car_service inject-vhal-event`). The UI re-renders from
        the same state, so an injected signal is immediately visible on screen -
        that IS the signal-to-UI verification demo."""
        with self._lock:
            key = f"{prop}:{area}" if area else prop
            if key not in self.vhal:
                return {"ok": False, "error": f"unknown property {key}"}
            cur = self.vhal[key]
            try:
                if isinstance(cur, bool):
                    value = value in (True, "true", "True", 1, "1", "on")
                elif isinstance(cur, float):
                    value = float(value)
                elif isinstance(cur, int):
                    value = int(float(value))
            except (TypeError, ValueError):
                return {"ok": False, "error": f"invalid value for {key}: {value!r}"}
            bounds = self._VHAL_RANGES.get(key)
            if bounds and not (bounds[0] <= value <= bounds[1]):
                return {"ok": False,
                        "error": f"{key} out of range {bounds}: {value!r}"}
            self.vhal[key] = value
            self._log("vhal", "inject", f"{key} = {value!r}")
            return {"ok": True, "prop": prop, "area": area, "value": value}

    def vhal_all(self) -> dict[str, Any]:
        with self._lock:
            return dict(self.vhal)

    # ---- adaptability triggers (for self-healing demos) --------------------

    def set_theme(self, theme: str) -> dict[str, Any]:
        with self._lock:
            self.vhal["NIGHT_MODE"] = theme == "night"
            self._log("system", "theme", theme)
            return {"ok": True, "theme": self.theme}

    def set_layout(self, mode: str) -> dict[str, Any]:
        with self._lock:
            if mode not in ("default", "shifted"):
                return {"ok": False, "error": "mode must be default|shifted"}
            self.layout = mode
            self._log("system", "layout", mode)
            return {"ok": True, "layout": mode}

    def events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return self.event_log[-limit:]


def _el(eid: str, etype: str, text: str, x: int, y: int, w: int, h: int,
        state: str | None = None) -> dict[str, Any]:
    el = {"id": eid, "type": etype, "text": text, "bbox": [x, y, w, h]}
    if state is not None:
        el["state"] = state
    return el


def _center_text(d: ImageDraw.ImageDraw, text: str, font: Any,
                 x: int, y: int, w: int, h: int, fill: str) -> None:
    try:
        l, t, r, b = d.textbbox((0, 0), text, font=font)
        tw, th = r - l, b - t
        d.text((x + (w - tw) / 2 - l, y + (h - th) / 2 - t), text, font=font, fill=fill)
    except Exception:
        d.text((x + 8, y + 8), text, font=font, fill=fill)
