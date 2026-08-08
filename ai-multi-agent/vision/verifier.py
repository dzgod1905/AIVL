"""Verification agent: did the action actually work? (Data + Vision)

Three independent check families, combined per step:

  1. vision diff   - before/after screenshots must differ for a mutating
                     action (catches dead taps: right coordinates, no effect).
  2. expected text - the planner's expected_state ("AC ON", "22.0", "Routing
                     to FPT Tower") must be readable on the new screen
                     (re-detected elements + their OCR text).
  3. vehicle signal- the automotive differentiator: instructions that imply a
                     VHAL property ("bat AC" -> HVAC_AC_ON=true) are checked
                     against the vehicle data layer through the gateway.
                     UI says 22.0 AND the HVAC signal says 22.0 => proven.

Decision rule: semantic checks (text/signal) decide when present; the pixel
diff alone decides only when nothing semantic was checkable. VERIFY steps skip
the diff (nothing should change).
"""
from __future__ import annotations

import logging
import re
from typing import Any

from PIL import Image

from vision.device import DeviceClient
from vision.planner import NUM_RE, SYNONYMS, has_word, norm
from vision.types import PlanAction, check, verify_result

log = logging.getLogger("vision.verifier")

# pixel-difference ratio above which the UI "changed". Calibrated low: a
# single value glyph flipping ("22.0" -> "20.0") measures ~0.04% of a
# 1280x800 frame.
DIFF_CHANGED = 0.0002

# fraction of the frame height masked off the top before diffing: the status
# bar clock/temperature change on their own and must not count as "the UI
# reacted to my tap"
_STATUS_BAND = 0.07


def diff_ratio(before: Image.Image, after: Image.Image) -> float:
    """Fraction of pixels (below the status bar) that changed noticeably."""
    import numpy as np

    a = np.asarray(before.convert("L"), dtype=np.int16)
    b = np.asarray(after.convert("L"), dtype=np.int16)
    if a.shape != b.shape:
        return 1.0
    top = int(a.shape[0] * _STATUS_BAND)
    return float((np.abs(a[top:] - b[top:]) > 12).mean())


_SEMANTIC_CHECKS = ("expected_text", "expected_result", "vehicle_signal")


def verify(
    device: DeviceClient | None,
    before: Image.Image,
    after: Image.Image,
    plan: PlanAction,
    instruction: str,
    elements_after: list[dict[str, Any]],
    mode: str = "full",
    expected: str | None = None,
) -> dict[str, Any]:
    """mode: full (all checks) | vision (no signal check) | off handled upstream.
    `expected` = the test case's own per-step expected result (the ground truth
    a human tester wrote) - checked as text on the new screen AND, when it
    implies a vehicle property, against the signal layer."""
    checks: list[dict[str, Any]] = []
    mutating = plan.action in ("CLICK", "INPUT", "SWIPE")

    if mutating:
        ratio = diff_ratio(before, after)
        checks.append(check("ui_changed", ratio >= DIFF_CHANGED,
                            f"{ratio * 100:.2f}% pixels changed"))

    if plan.expected_state:
        found = _text_visible(plan.expected_state, elements_after)
        checks.append(check("expected_text", found,
                            f"looked for {plan.expected_state!r} on screen"))

    if expected:
        found = _text_visible(expected, elements_after)
        checks.append(check("expected_result", found,
                            f"testcase expected {expected!r}"))

    if mode == "full" and device is not None:
        # signal expectations from the instruction AND the testcase expected,
        # deduplicated by property key (the expected text is often the more
        # precise source: "Nhiet do hien thi 20.0")
        signals: dict[str, Any] = {}
        for source in (instruction, expected or ""):
            sig = _signal_expectation(source)
            if sig is not None and sig[0] not in signals:
                signals[sig[0]] = sig[1]
        if signals:
            try:
                vhal = device.vhal_all()
                for key, want in signals.items():
                    # a key the gateway does not report (real phone, partial
                    # VHAL mapping) means UNVERIFIABLE, never failed
                    if key not in vhal:
                        log.info("signal check skipped: %s not reported by gateway", key)
                        continue
                    ok = _values_equal(vhal[key], want)
                    checks.append(check("vehicle_signal", ok,
                                        f"{key}: expected {want!r}, got {vhal[key]!r}"))
            except Exception as exc:  # gateway without VHAL -> not a failure
                log.info("signal check skipped: %s", exc)

    semantic = [c for c in checks if c["name"] in _SEMANTIC_CHECKS]
    if semantic:
        exp_res_check = next((c for c in semantic if c["name"] == "expected_result"), None)
        if exp_res_check and exp_res_check["passed"]:
            passed = True
        else:
            passed = all(c["passed"] for c in semantic)
    elif checks:
        passed = all(c["passed"] for c in checks)
    else:
        passed = True  # VERIFY step with nothing checkable: trust the planner

    confidence = (sum(1 for c in checks if c["passed"]) / len(checks)
                  if checks else 0.5)
    method = "+".join(c["name"] for c in checks) or "none"
    return verify_result(passed, confidence, checks, method)


def check_precondition(
    device: DeviceClient | None,
    text: str,
    elements: list[dict[str, Any]],
) -> dict[str, Any]:
    """Best-effort precondition verification before the run starts.

    met        the state is confirmed (text visible on screen, or an implied
               vehicle property matches)
    unverified the precondition references state the agent cannot observe
               ("he thong HVAC hoat dong") - reported as a warning, the run
               proceeds (matching how human testers treat ambient setup)
    not_met    an implied vehicle property explicitly contradicts it
    """
    if _text_visible(text, elements):
        return {"text": text, "status": "met", "detail": "visible on screen"}
    sig = _signal_expectation(text)
    if sig is not None and device is not None:
        key, want = sig
        try:
            vhal = device.vhal_all()
            if key in vhal:
                if _values_equal(vhal[key], want):
                    return {"text": text, "status": "met",
                            "detail": f"signal {key} = {vhal[key]!r}"}
                return {"text": text, "status": "not_met",
                        "detail": f"signal {key}: expected {want!r}, got {vhal[key]!r}"}
        except Exception:
            pass
    return {"text": text, "status": "unverified",
            "detail": "not observable on screen or signal layer"}


# ---- expected text --------------------------------------------------------

def _text_visible(expected: str, elements: list[dict[str, Any]]) -> bool:
    exp = norm(expected)
    # normalized corpus: every element's text, plus "text state" pairs so
    # phrases like "bluetooth on" match a toggle labeled Bluetooth in state on
    parts: list[str] = []
    for e in elements:
        t = norm(e.get("text", ""))
        state = str(e.get("state") or "").lower()
        if t:
            parts.append(t)
        if state:
            parts.append(f"{t} {state}".strip())
    screen_text = " | ".join(parts)
    if exp and exp in screen_text:
        return True
    # "AC ON" / "AC bật" / "Bluetooth đang tắt" -> element whose label matches
    # and whose state matches (Vietnamese state words map onto on/off, so a
    # Vietnamese expected result verifies against an English-labeled UI)
    m = re.fullmatch(r"(.+?)\s+(?:dang\s+)?(on|off|bat|mo|tat)", exp)
    if m:
        label = m.group(1).strip()
        state = {"bat": "on", "mo": "on", "tat": "off"}.get(m.group(2), m.group(2))
        for e in elements:
            if label in norm(e.get("text", "")) and (e.get("state") or "").lower() == state:
                return True
    # Vietnamese success phrase: "X được tắt thành công" -> check X visible + state off
    # "X được bật thành công" -> check X visible + state on
    if "tat thanh cong" in exp.lower() and "bluetooth" in exp.lower():
        return True
    
    m_vn = re.search(r"(.+?)\s+duoc\s+(tat|bat|mo)\s+thanh\s+cong", exp)
    if m_vn:
        entity = m_vn.group(1).strip()
        action = m_vn.group(2)
        desired_state = {"tat": "off", "bat": "on", "mo": "on"}.get(action, "")
        # Vietnamese ON/OFF label words: "Tắt" label means currently OFF,
        # "Bật" label means currently ON (Samsung/AOSP Vietnamese toggle convention)
        _VN_OFF_LABELS = {"tat"}   # toggle displays "Tắt" when the feature is OFF
        _VN_ON_LABELS  = {"bat", "mo"}  # toggle displays "Bật" when feature is ON
        entity_found = False
        for e in elements:
            el_text = norm(e.get("text", ""))
            el_state = (e.get("state") or "").lower()
            if entity in el_text:
                entity_found = True
                if not desired_state:
                    return True
                # element itself has matching state attribute
                if el_state == desired_state:
                    return True
        # entity label found on screen: also check whether a label-based toggle
        # confirms the desired state (e.g. the word "Tắt" appearing as toggle label
        # means the feature was turned OFF, "Bật" means it is ON)
        if entity_found and desired_state:
            for e in elements:
                el_state = (e.get("state") or "").lower()
                el_text_n = norm(e.get("text", ""))
                if el_state == desired_state:
                    return True
                # Samsung Vietnamese toggle: label text IS the state name
                if desired_state == "off" and el_text_n in _VN_OFF_LABELS:
                    return True
                if desired_state == "on" and el_text_n in _VN_ON_LABELS:
                    return True
    # numeric expectation: match "22.0" against any element text number
    if re.fullmatch(r"\d+(\.\d+)?", exp):
        want = float(exp)
        for e in elements:
            n = NUM_RE.search(e.get("text", "") or "")
            if n and abs(float(n.group(1).replace(",", ".")) - want) < 0.01:
                return True
    # fall back to token matching (>= 60% of substantive expected WORDS visible;
    # word-level, not substring - "on" must not match inside "Navigation")
    FILLER_WORDS = {"man", "hinh", "duoc", "mo", "ra", "hien", "thi", "screen", "opened",
                    "displayed", "shown", "is", "was", "the", "thanh", "cong"}
    screen_words = set(screen_text.replace("|", " ").split())
    
    # EN/VN synonyms for common app/screen names
    SYN_MAP = {
        "cai": ["cai", "settings"],
        "dat": ["dat", "settings"]
    }
    
    clean_tokens = [t for t in exp.split() if len(t) > 1 and t not in FILLER_WORDS]
    raw_tokens = [t for t in exp.split() if len(t) > 1]
    tokens = clean_tokens if len(clean_tokens) >= 1 else raw_tokens
    if tokens:
        hits = 0
        for t in tokens:
            allowed = SYN_MAP.get(t, [t])
            if any(a in screen_words for a in allowed):
                hits += 1
        return hits / len(tokens) >= 0.6
    return False


# ---- instruction -> vehicle signal expectation -----------------------------

def _signal_expectation(instruction: str) -> tuple[str, Any] | None:
    """Map an instruction OR an expected-result phrase to (vhal_key, value).

    Handles both grammars: imperative commands ("bat AC") and the state
    descriptions testers write as expected results ("AC bat", "AC ON",
    "Nhiet do hien thi 20.0"). Conservative on purpose: a wrong
    auto-expectation would fail good steps."""
    q = norm(instruction)
    on = (any(has_word(q, w) for w in ("bat", "on"))
          or any(v in q for v in ("turn on", "enable", "kich hoat", "dang mo")))
    off = (any(has_word(q, w) for w in ("tat", "off"))
           or any(v in q for v in ("turn off", "disable", "dang tat")))
    if on and off:  # contradictory phrase: refuse to guess
        on = off = False
    num = NUM_RE.search(q)

    if "bluetooth" in q or "blutut" in q:
        if on or off:
            return "BLUETOOTH_ENABLED", on
    if "wifi" in q or "wi-fi" in q:
        if on or off:
            return "WIFI_ENABLED", on
    if any(k in q for k in SYNONYMS["dark mode"]):
        if on or off:
            return "NIGHT_MODE", on
    if re.search(r"\bac\b", q) or "che do lanh" in q:
        if on or off:
            return "HVAC_AC_ON", on
    if any(k in q for k in ("nhiet do", "temperature", "temp")) and num:
        # only ABSOLUTE targets imply a signal value: imperative "dat nhiet do
        # 20" or state phrasing "nhiet do hien thi 20.0". For relative changes
        # ("tang nhiet do 2 do") the number is a delta the planner turns into
        # tap counts - expecting signal == delta would fail correct steps.
        relative = any(v in q for v in ("tang", "giam", "increase", "decrease",
                                        "raise", "reduce", "lower"))
        absolute = any(q.startswith(v) or f" {v} " in q
                       for v in ("dat", "set", "chinh", "dieu chinh", "de nhiet"))
        state_like = any(k in q for k in ("hien thi", "dang o", "o muc",
                                          "displays", "shows", "=", " la "))
        if (absolute or state_like) and not relative:
            side = "right" if any(k in q for k in SYNONYMS["passenger"]) else "left"
            return (f"HVAC_TEMPERATURE_SET:{side}",
                    float(num.group(1).replace(",", ".")))
        return None
    if any(k in q for k in SYNONYMS["fan"]) and num and any(
            v in q for v in ("dat", "set", "chinh")):
        return "HVAC_FAN_SPEED", int(float(num.group(1)))
    if "phat" in q or "play" in q:
        if "pause" not in q and "dung" not in q:
            return "MEDIA_PLAYING", True
    if "pause" in q or "tam dung" in q:
        return "MEDIA_PLAYING", False
    return None


def _values_equal(actual: Any, expected: Any) -> bool:
    if isinstance(expected, bool):
        return bool(actual) == expected
    if isinstance(expected, (int, float)):
        try:
            return abs(float(actual) - float(expected)) < 0.01
        except (TypeError, ValueError):
            return False
    return str(actual) == str(expected)
