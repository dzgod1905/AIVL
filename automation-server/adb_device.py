"""ADB device backend - the same interface as SimAAOS, on real hardware.

Plug in an Android phone / AAOS head unit / emulator (USB debugging on), set
DEVICE_BACKEND=adb, restart automation-server: the whole stack (web ->
orchestrator -> vision agents -> gateway) now drives the real screen. No AI
code changes - the /device/* contract is the seam. Run
`python preflight.py` first: it exercises this exact chain and prints a
PASS/FAIL table before a demo.

What maps to what (each with a fallback for devices that misbehave):
    screenshot   adb exec-out screencap -p; PNG magic validated, CRLF-mangling
                 repaired, falls back to screencap-to-/sdcard + cat
    tap/swipe    adb shell input tap|swipe
    input_text   adb shell input text (ASCII-safe subset only; rejects the
                 rest with a clear error - unicode needs an IME bridge)
    elements     adb exec-out uiautomator dump /dev/tty; falls back to dumping
                 the default file and cat-ing it (some builds refuse /dev/tty)
    vhal_*       adb shell cmd car_service ... - AAOS builds only, best-effort;
                 phones return a clear "unsupported" instead of crashing runs.
    set_theme    adb shell cmd uimode night yes|no
    set_layout   unsupported (simulator-only demo hook)

Env: ADB_PATH (default "adb" on PATH), ADB_SERIAL (default: the only device).
"""
from __future__ import annotations

import base64
import os
import re
import subprocess
import time
from typing import Any
from xml.etree import ElementTree

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_REMOTE_TMP = "/sdcard/__vision_gateway_tmp"

# AAOS VehiclePropertyIds (android.car.VehiclePropertyIds). Verified constants;
# area ids for seats follow VehicleAreaSeat (ROW_1_LEFT=1, ROW_1_RIGHT=4).
VHAL_PROP_IDS = {
    "HVAC_TEMPERATURE_SET": 358614275,
    "HVAC_AC_ON": 354419973,
    "HVAC_FAN_SPEED": 356517120,
    "HVAC_AUTO_ON": 354419978,
}

# Area ids are MASKS on the reference AAOS emulator VHAL, not bare seat ids:
# left = ROW_1_LEFT|ROW_2_LEFT|ROW_2_CENTER = 0x31, right = ROW_1_RIGHT|
# ROW_2_RIGHT = 0x44, and the "global" HVAC props are configured on HVAC_ALL
# = 0x75 (asking for area 0 errors out). Real HU images may differ - override
# with env VHAL_AREA_IDS=left:49,right:68,all:117 after checking the build's
# `cmd car_service get-carpropertyconfig <propId>`.
def _load_area_ids() -> dict[str | None, int]:
    ids: dict[str | None, int] = {"left": 49, "right": 68, "all": 117}
    raw = os.getenv("VHAL_AREA_IDS", "").strip()
    for part in raw.split(","):
        if ":" in part:
            name, _, val = part.partition(":")
            try:
                ids[name.strip()] = int(val)
            except ValueError:
                pass
    ids[None] = ids[""] = ids["all"]
    return ids


VHAL_AREA_IDS = _load_area_ids()

# value line of `cmd car_service get-property-value` across AAOS versions:
# A13 "floatValues: [22.0]" / "int32Values: [1]", A14+ "Value: 22.0" /
# "Value: TRUE". Empty lists fail the capture so the search advances to the
# populated field.
_VHAL_VALUE_RE = re.compile(
    r"(?i)values?\s*[:=]\s*\[?\s*(TRUE|FALSE|-?\d+(?:\.\d+)?)")
_VHAL_ERROR_RE = re.compile(
    r"(?i)(can\s*not|cannot) get property value|not supported by HAL|"
    r"no property|invalid area")

# uiautomator class -> element taxonomy (first suffix match wins)
_CLASS_TYPE = [
    ("EditText", "input"),
    ("Switch", "toggle"),
    ("SemSwitch", "toggle"),
    ("ToggleButton", "toggle"),
    ("CheckBox", "toggle"),
    ("CompoundButton", "toggle"),
    ("SeekBar", "slider"),
    ("Button", "button"),
    ("ImageButton", "button"),
    ("TabWidget", "tab"),
    ("TextView", "text"),
    ("ImageView", "icon"),
]

_BOUNDS = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")

# characters `adb shell input text` handles reliably; anything else would
# either break the device-side shell parse or be dropped silently
SAFE_TEXT_RE = re.compile(r"[A-Za-z0-9 .,:@/_+#*()\[\]-]*\Z")


def parse_uiautomator_xml(xml: str) -> list[dict[str, Any]]:
    """uiautomator dump XML -> the element taxonomy the vision side speaks.

    Module-level (no device needed) so it is unit-testable against canned
    dumps. Filters zero/negative-area nodes and keeps nodes that are clickable
    OR labeled (text/content-desc) - the practical visibility filter."""
    start = xml.find("<?xml")
    if start > 0:
        xml = xml[start:]
    end = xml.rfind(">")
    if end > 0:
        xml = xml[:end + 1]
    root = ElementTree.fromstring(xml)

    els: list[dict[str, Any]] = []
    for i, node in enumerate(root.iter("node")):
        m = _BOUNDS.match(node.get("bounds", ""))
        if not m:
            continue
        x1, y1, x2, y2 = (int(v) for v in m.groups())
        w, h = x2 - x1, y2 - y1
        if w <= 0 or h <= 0 or x1 < 0 or y1 < 0:
            continue
        text = node.get("text") or node.get("content-desc") or ""
        clickable = node.get("clickable") == "true"
        if not clickable and not text.strip():
            continue
        cls = node.get("class", "")
        etype = next((t for suffix, t in _CLASS_TYPE if suffix in cls),
                     "button" if clickable else "text")
        checked = node.get("checked")
        el: dict[str, Any] = {
            "id": node.get("resource-id") or f"node_{i}",
            "type": etype, "text": text.strip(), "bbox": [x1, y1, w, h],
        }
        if checked in ("true", "false") and etype == "toggle":
            el["state"] = "on" if checked == "true" else "off"
        els.append(el)
    return els


def encode_input_text(text: str) -> str:
    """The device-shell-safe argument for `input text`: %s space encoding
    (decoded by the input binary) wrapped in single quotes (inert to mksh)."""
    return "'" + text.replace(" ", "%s") + "'"


def repair_png(raw: bytes) -> bytes | None:
    """Validate/repair a screencap payload.

    Some adb/shell combinations translate \\n to \\r\\n in binary output (the
    classic `adb shell screencap` bug). exec-out avoids it on modern adb, but
    when the magic is off we try the canonical repair before giving up."""
    if raw.startswith(_PNG_MAGIC):
        return raw
    fixed = raw.replace(b"\r\n", b"\n")
    if fixed.startswith(_PNG_MAGIC):
        return fixed
    return None


class AdbDevice:
    def __init__(self, serial: str | None = None, adb_path: str = "adb") -> None:
        self.adb = adb_path
        self.serial = serial
        self._size: tuple[int, int] | None = None
        self.event_log: list[dict[str, Any]] = []

    # ---- plumbing ---------------------------------------------------------

    def _cmd(self, *args: str) -> list[str]:
        base = [self.adb]
        if self.serial:
            base += ["-s", self.serial]
        return base + list(args)

    def _run(self, args: list[str], timeout: float) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(args, capture_output=True, timeout=timeout)
        except FileNotFoundError as exc:
            raise RuntimeError(
                f"adb binary not found at {self.adb!r} - install Android "
                "platform-tools and/or set ADB_PATH") from exc
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"adb timed out: {' '.join(args)}") from exc

    def _shell(self, *args: str, timeout: float = 15.0) -> str:
        out = self._run(self._cmd("shell", *args), timeout)
        if out.returncode != 0:
            raise RuntimeError(
                f"adb shell {' '.join(args)} failed: "
                f"{out.stderr.decode(errors='replace').strip()}")
        return out.stdout.decode(errors="replace")

    def _exec_out(self, *args: str, timeout: float = 20.0) -> bytes:
        out = self._run(self._cmd("exec-out", *args), timeout)
        if out.returncode != 0:
            raise RuntimeError(
                f"adb exec-out {' '.join(args)} failed: "
                f"{out.stderr.decode(errors='replace').strip()}")
        return out.stdout

    def _log(self, source: str, event: str, detail: str) -> None:
        self.event_log.append({"ts": round(time.time(), 3), "source": source,
                               "event": event, "detail": detail})
        if len(self.event_log) > 500:
            del self.event_log[:100]

    def _getprop(self, prop: str) -> str:
        try:
            return self._shell("getprop", prop).strip()
        except RuntimeError:
            return ""

    # ---- lifecycle --------------------------------------------------------

    def reset(self) -> None:
        """Wake the screen, clear the keyguard, go home - the state every
        test case assumes. Each step is best-effort (a HU without a keyguard
        must not fail reset)."""
        for step in (("input", "keyevent", "KEYCODE_WAKEUP"),
                     ("wm", "dismiss-keyguard"),
                     ("input", "keyevent", "KEYCODE_HOME")):
            try:
                self._shell(*step)
            except RuntimeError:
                pass
        self._log("system", "reset", "wakeup + dismiss-keyguard + HOME")

    def info(self) -> dict[str, Any]:
        w, h = self._screen_size()
        night = "unknown"
        try:
            night = "night" if "yes" in self._shell("cmd", "uimode", "night") else "day"
        except RuntimeError:
            pass
        return {"backend": "adb", "serial": self.serial, "width": w, "height": h,
                "theme": night, "layout": "n/a",
                "model": self._getprop("ro.product.model"),
                "android": self._getprop("ro.build.version.release")}

    def _screen_size(self) -> tuple[int, int]:
        """`wm size` reports 'Physical size' and, when resized, 'Override
        size' - the override is what screencap/input actually use."""
        if self._size is None:
            out = self._shell("wm", "size")
            override = re.search(r"Override size:\s*(\d+)x(\d+)", out)
            physical = re.search(r"(\d+)x(\d+)", out)
            m = override or physical
            self._size = (int(m.group(1)), int(m.group(2))) if m else (1080, 1920)
        return self._size

    # ---- observation ------------------------------------------------------

    def screenshot(self) -> tuple[bytes, int, int]:
        try:
            png = repair_png(self._exec_out("screencap", "-p"))
        except RuntimeError:
            png = None
        if png is None:
            # device whose exec-out still mangles binary: capture to a remote
            # file (binary-safe) and stream it back
            self._shell("screencap", "-p", f"{_REMOTE_TMP}.png")
            try:
                png = repair_png(self._exec_out("cat", f"{_REMOTE_TMP}.png"))
            finally:
                try:
                    self._shell("rm", "-f", f"{_REMOTE_TMP}.png")
                except RuntimeError:
                    pass
            if png is None:
                raise RuntimeError("screencap produced no valid PNG "
                                   "(both exec-out and /sdcard fallback)")
        w, h = self._screen_size()
        return png, w, h

    def screenshot_b64(self) -> dict[str, Any]:
        raw, w, h = self.screenshot()
        return {"image_b64": base64.b64encode(raw).decode(), "width": w,
                "height": h, "format": "png", "ts": time.time()}

    def elements(self) -> list[dict[str, Any]]:
        """uiautomator dump -> taxonomy. /dev/tty first (no filesystem
        round-trip); some builds refuse it, so fall back to the default dump
        file + cat."""
        try:
            xml = self._exec_out("uiautomator", "dump", "/dev/tty").decode(
                errors="replace")
            return parse_uiautomator_xml(xml)
        except (RuntimeError, ElementTree.ParseError):
            pass
        self._shell("uiautomator", "dump", f"{_REMOTE_TMP}.xml")
        try:
            xml = self._exec_out("cat", f"{_REMOTE_TMP}.xml").decode(errors="replace")
        finally:
            try:
                self._shell("rm", "-f", f"{_REMOTE_TMP}.xml")
            except RuntimeError:
                pass
        try:
            return parse_uiautomator_xml(xml)
        except ElementTree.ParseError as exc:
            raise RuntimeError(f"uiautomator dump unparseable: {exc}") from exc

    def events(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.event_log[-limit:]

    # ---- control ----------------------------------------------------------

    def tap(self, x: int, y: int) -> dict[str, Any]:
        self._shell("input", "tap", str(x), str(y))
        self._log("ui", "tap", f"({x},{y})")
        return {"ok": True}

    def swipe(self, x1: int, y1: int, x2: int, y2: int,
              duration_ms: int = 300) -> dict[str, Any]:
        # the gesture itself runs on-device for duration_ms: the adb timeout
        # must scale with it or long swipes "fail" while still completing
        self._shell("input", "swipe", str(x1), str(y1), str(x2), str(y2),
                    str(duration_ms), timeout=max(15.0, duration_ms / 1000 + 10))
        self._log("ui", "swipe", f"({x1},{y1})->({x2},{y2})")
        return {"ok": True}

    def input_text(self, text: str) -> dict[str, Any]:
        """`input text` cannot type non-ASCII (Vietnamese/emoji): reject with a
        clear error instead of typing garbage (unicode needs an IME bridge like
        ADBKeyBoard - integration-team territory). The argument is re-parsed by
        the DEVICE-side shell, so it is single-quoted there: that neutralizes
        ( ) # * [ ] for mksh, and a quote itself can never be embedded because
        ' is outside SAFE_TEXT_RE."""
        if not text:
            return {"ok": True, "note": "empty text - nothing to type"}
        if not SAFE_TEXT_RE.match(text):
            self._log("ui", "input_text_rejected", repr(text))
            return {"ok": False,
                    "error": "text contains characters `adb shell input text` "
                             "cannot type (non-ASCII or a quote character)"}
        self._shell("input", "text", encode_input_text(text))
        self._log("ui", "input_text", repr(text))
        return {"ok": True}

    # ---- vehicle signals (AAOS builds only) --------------------------------

    def vhal_get(self, prop: str, area: str | None = None) -> dict[str, Any]:
        pid = VHAL_PROP_IDS.get(prop)
        if pid is None:
            return {"ok": False, "error": f"no VHAL id mapped for {prop}"}
        try:
            out = self._shell("cmd", "car_service", "get-property-value",
                              str(pid), str(VHAL_AREA_IDS.get(area, VHAL_AREA_IDS["all"])))
            if _VHAL_ERROR_RE.search(out):
                return {"ok": False, "error": out.strip()[:200]}
            m = _VHAL_VALUE_RE.search(out)
            if m is None:
                # never hand raw dump text to the verifier as a "value"
                return {"ok": False,
                        "error": f"unparseable car_service output: {out.strip()[:120]!r}"}
            token = m.group(1)
            value: Any = (token.upper() == "TRUE") if token.upper() in ("TRUE", "FALSE") \
                else float(token)
            return {"ok": True, "prop": prop, "area": area, "value": value}
        except RuntimeError as exc:  # phone / non-car build
            return {"ok": False, "error": f"car_service unavailable: {exc}"}

    def vhal_all(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for prop in VHAL_PROP_IDS:
            areas = ["left", "right"] if prop == "HVAC_TEMPERATURE_SET" else [None]
            for area in areas:
                res = self.vhal_get(prop, area)
                if res.get("ok"):
                    key = f"{prop}:{area}" if area else prop
                    out[key] = res["value"]
        return out

    def vhal_set(self, prop: str, value: Any, area: str | None = None) -> dict[str, Any]:
        """`inject-vhal-event <prop> [zone] <value>` - the zone must be passed
        or car_service defaults to GLOBAL(0) and seat-zoned props silently
        no-op. Booleans go as lowercase true/false (AOSP parses them with
        Boolean.parseBoolean, where "1" reads as FALSE). Note: injection fakes
        an event to car-service listeners; a follow-up get on a real build may
        still read the pre-injection VHAL value."""
        pid = VHAL_PROP_IDS.get(prop)
        if pid is None:
            return {"ok": False, "error": f"no VHAL id mapped for {prop}"}
        # isinstance(bool) must precede any numeric handling: bool is an int
        data = ("true" if value else "false") if isinstance(value, bool) else str(value)
        try:
            self._shell("cmd", "car_service", "inject-vhal-event", str(pid),
                        str(VHAL_AREA_IDS.get(area, VHAL_AREA_IDS["all"])), data)
            self._log("vhal", "inject", f"{prop}[{area}] = {data}")
            return {"ok": True, "prop": prop, "area": area, "value": value}
        except RuntimeError as exc:
            return {"ok": False, "error": f"car_service unavailable: {exc}"}

    # ---- adaptability triggers --------------------------------------------

    def set_theme(self, theme: str) -> dict[str, Any]:
        self._shell("cmd", "uimode", "night", "yes" if theme == "night" else "no")
        self._log("system", "theme", theme)
        return {"ok": True, "theme": theme}

    def set_layout(self, mode: str) -> dict[str, Any]:
        return {"ok": False, "error": "layout shift is a simulator-only demo hook"}
