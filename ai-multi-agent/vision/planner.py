"""Planner agent: one instruction + the detected elements -> one PlanAction.

Grounding strategy (the anti-hallucination core of the whole system):
the planner ONLY selects a numbered element from the Set-of-Marks list. It
never invents coordinates. Guardrails validate every LLM reply (action in the
allowed set, element id exists, interactable) and anything invalid drops to
the deterministic rule engine - so the device can never receive a
hallucinated command.

Two engines:
  - LLM planner: SoM element table (+ optionally the SoM image) in the prompt,
    strict JSON out. Best at fuzzy phrasing and multi-lingual instructions.
  - Rule planner: intent lexicon (VN + EN, accent-insensitive) + fuzzy element
    matching. Deterministic, offline, and the fallback target for guardrails.
    It also computes `repeat` for value-seeking intents ("set temp 22" ->
    tap [+] four times from 20.0).

Raises TargetNotFound when no element matches - the Self-Healing agent owns
what happens next (re-detect, OCR match, VLM fallback, re-plan).
"""
from __future__ import annotations

import difflib
import logging
import re
import unicodedata
from typing import Any

from vision import llm
from vision.som import element_table
from vision.types import PlanAction

log = logging.getLogger("vision.planner")


class TargetNotFound(Exception):
    """No detected element matches the instruction's target."""

    def __init__(self, instruction: str, target: str, detail: str = ""):
        super().__init__(f"no element matches {target!r} for {instruction!r} {detail}")
        self.instruction = instruction
        self.target = target


# ---- text normalization (Vietnamese-friendly) ------------------------------

def norm(s: str) -> str:
    """lowercase + strip Vietnamese diacritics so 'Điều hòa' == 'dieu hoa'."""
    s = unicodedata.normalize("NFD", (s or "").lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return s.replace("đ", "d").strip()  # đ -> d


# Vietnamese/English concept -> tokens that appear in on-screen labels.
# Matching runs on normalized text, so accents never matter.
SYNONYMS: dict[str, list[str]] = {
    "climate": ["dieu hoa", "khi hau", "may lanh", "hvac", "climate"],
    "settings": ["cai dat", "thiet lap", "settings", "setting"],
    "navigation": ["dieu huong", "ban do", "chi duong", "navigation", "map"],
    "media": ["nhac", "am nhac", "bai hat", "media", "music", "phat nhac"],
    "home": ["trang chu", "man hinh chinh", "home"],
    "bluetooth": ["bluetooth", "blutut"],
    "wi-fi": ["wifi", "wi-fi", "mang khong day"],
    "dark mode": ["che do toi", "giao dien toi", "nen toi", "dark mode", "che do ban dem"],
    "ac": ["ac", "dieu hoa lanh", "che do lanh"],
    "auto": ["auto", "tu dong"],
    "fan": ["quat", "fan", "gio"],
    "volume": ["am luong", "volume", "tieng"],
    "driver": ["ghe lai", "ben lai", "ben trai", "trai", "driver", "left"],
    "passenger": ["ghe phu", "ben phu", "ben phai", "phai", "passenger", "right"],
    "go": ["go", "di", "bat dau"],
}

_TOGGLE_ON = ("bat ", "mo ", "enable", "turn on", "switch on", "kich hoat")
_TOGGLE_OFF = ("tat ", "disable", "turn off", "switch off", "huy")
_INPUT_VERBS = ("nhap", "type", "input", "enter", "tim kiem", "search", "go den", "dien")
_SWIPE_VERBS = ("vuot", "swipe", "keo", "cuon", "scroll", "luot")
_VERIFY_VERBS = ("kiem tra", "xac nhan", "verify", "check", "dam bao", "expect")
_INCREASE = ("tang", "increase", "raise", "len")
_DECREASE = ("giam", "decrease", "reduce", "lower", "xuong")
_SET_VERBS = ("dat", "set", "chinh", "dieu chinh", "de nhiet")

NUM_RE = re.compile(r"(\d+(?:[.,]\d+)?)")
_QUOTED = re.compile(r"[\"'“”]([^\"'“”]+)[\"'“”]")

# WAIT needs the verb as a whole word IMMEDIATELY followed by the number
# ("cho 2 giay", "wait 3", "sleep 500ms"). A bare token test is not enough:
# after diacritic stripping, "doi" (wait) collides with "Đổi" (change) and
# "cho" is a prefix of "Chọn" - both real Vietnamese instructions that must
# NOT become no-op WAIT steps.
_WAIT_RE = re.compile(
    r"(?:^|\s)(?:cho|doi|wait|sleep)\s+(\d+(?:[.,]\d+)?)\s*(ms|giay|s|sec|seconds?)?(?=\s|$)")


def has_word(q: str, key: str) -> bool:
    """Word-boundary containment on normalized text ('ac' must not match
    inside 'nhac'). Public: the healer's text matcher uses the same rule."""
    return re.search(rf"(?<!\w){re.escape(key)}(?!\w)", q) is not None


def plan_next(
    instruction: str,
    elements: list[dict[str, Any]],
    history: list[str] | None = None,
    mode: str = "auto",
    som_image_b64: str | None = None,
) -> PlanAction:
    """mode: auto (LLM first if keys exist, guarded by rules) | llm | rules."""
    history = history or []
    if mode in ("auto", "llm") and llm.available():
        try:
            return _plan_llm(instruction, elements, history, som_image_b64)
        except TargetNotFound:
            raise
        except Exception as exc:
            log.info("llm planner failed -> rules: %s", exc)
    return _plan_rules(instruction, elements)


# ---- LLM engine ------------------------------------------------------------

_LLM_SYSTEM = """You are the Planner agent of a vision-based UI navigation
system for automotive HMIs (Android Automotive). You receive ONE instruction
and the list of UI elements DETECTED on the current screen, each with a
numeric id in [brackets].

Rules:
- You may ONLY act on elements from the list, referenced by their id number.
  NEVER invent coordinates or ids.
- One physical action per reply. Allowed actions:
  CLICK  (target_element_id required; use "repeat" N to tap N times, e.g. a
          [+] button to raise a temperature from its current to a target value)
  INPUT  (target_element_id = the input field, value = the text to type)
  SWIPE  (swipe_direction = up|down|left|right)
  WAIT   (value = milliseconds)
  VERIFY (assert current state already satisfies the instruction; use it when
          the toggle/value is ALREADY in the requested state)
  DONE   (the instruction requires no further action)
- expected_state: a short text that should be visible/true AFTER the action
  (e.g. "AC ON", "22.0", "Routing to FPT Tower"). The Verifier checks it.
- Read toggle states ("state=on/off") and current values from the element list
  before deciding.
Reply with ONLY a JSON object:
{"thought": "...", "action": "CLICK", "target_element_id": 7, "value": null,
 "swipe_direction": null, "repeat": 1, "expected_state": "...", "confidence": 0.9}"""


def _plan_llm(instruction: str, elements: list[dict[str, Any]],
              history: list[str], som_image_b64: str | None) -> PlanAction:
    user = (
        f"Instruction: {instruction}\n\n"
        f"Recent actions:\n" + ("\n".join(history[-5:]) or "(none)") + "\n\n"
        f"Detected elements:\n{element_table(elements)}"
    )
    reply, model = llm.complete(_LLM_SYSTEM, user, image_b64=som_image_b64,
                                max_tokens=700)
    data = llm.extract_json(reply)
    action = PlanAction(**{**data, "planner": "llm"})
    _validate(action, elements)
    log.info("llm planner (%s): %s -> %s", model, instruction, action.action)
    return action


def _validate(action: PlanAction, elements: list[dict[str, Any]]) -> None:
    """Deterministic guardrails on every LLM decision."""
    ids = {el["element_id"] for el in elements}
    if action.action in ("CLICK", "INPUT"):
        if action.target_element_id is None or action.target_element_id not in ids:
            raise ValueError(
                f"planner chose invalid element id {action.target_element_id}")
    if action.action == "INPUT" and not (action.value or "").strip():
        raise ValueError("INPUT without text value")
    if action.action == "SWIPE" and action.swipe_direction is None:
        raise ValueError("SWIPE without direction")
    if action.action == "WAIT":
        try:
            ms = int(float(action.value or "0"))
        except ValueError as exc:
            raise ValueError(f"WAIT with non-numeric value: {action.value!r}") from exc
        if not 0 < ms <= 30_000:
            raise ValueError(f"WAIT out of range: {ms}ms")


# ---- rule engine -----------------------------------------------------------

def plan_rules(instruction: str, elements: list[dict[str, Any]]) -> PlanAction:
    """Public entry to the deterministic engine (used by the healer)."""
    return _plan_rules(instruction, elements)


def _plan_rules(instruction: str, elements: list[dict[str, Any]]) -> PlanAction:
    q = norm(instruction)

    wait = _WAIT_RE.search(q)
    if wait:
        val = float(wait.group(1).replace(",", "."))
        unit = wait.group(2) or ""
        if unit == "ms":
            ms = int(val)
        elif unit:                      # giay / s / sec / seconds
            ms = int(val * 1000)
        else:                           # bare number: <60 reads as seconds
            ms = int(val * 1000) if val < 60 else int(val)
        ms = max(1, min(30_000, ms))
        return PlanAction(action="WAIT", value=str(ms), planner="rules",
                          thought=f"wait {ms}ms", confidence=0.9)

    if any(q.startswith(v) for v in _VERIFY_VERBS):
        expected = _QUOTED.search(instruction)
        return PlanAction(action="VERIFY", planner="rules", confidence=0.8,
                          expected_state=expected.group(1) if expected else instruction,
                          thought="explicit verification step")

    if any(v in q for v in _SWIPE_VERBS):
        direction = "down"
        if any(w in q for w in ("len", "up", "tren")):
            direction = "up"
        elif any(w in q for w in ("trai", "left")):
            direction = "left"
        elif any(w in q for w in ("phai", "right")):
            direction = "right"
        return PlanAction(action="SWIPE", swipe_direction=direction,
                          planner="rules", confidence=0.8,
                          thought=f"swipe {direction}")

    if any(v in q for v in _INPUT_VERBS):
        quoted = _QUOTED.search(instruction)
        value = quoted.group(1) if quoted else _tail_after_verb(instruction, _INPUT_VERBS)
        field = _best_match(q, elements, types=("input",), required=False)
        if field is None:
            raise TargetNotFound(instruction, "input field")
        return PlanAction(action="INPUT", target_element_id=field["element_id"],
                          value=value, planner="rules", confidence=0.8,
                          expected_state=value,
                          thought=f"type {value!r} into [{field['element_id']}]")

    # value-seeking: "dat nhiet do 22" / "tang am luong 2 nac" / "giam quat"
    seek = _plan_value_seek(q, instruction, elements)
    if seek is not None:
        return seek

    # toggle on/off with state awareness
    want_on = any(q.startswith(v) or f", {v}" in q for v in _TOGGLE_ON)
    want_off = any(q.startswith(v) or f", {v}" in q for v in _TOGGLE_OFF)
    if want_on or want_off:
        toggle = _best_match(q, elements, types=("toggle",), required=False)
        # state-aware logic only applies to real toggles: type says so (RT-DETR/
        # oracle) OR an on/off state was attached. Keeps "mo Climate" (a tab)
        # out of this branch even though "mo" is a toggle verb.
        if toggle is not None and toggle["type"] != "toggle" \
                and toggle.get("state") not in ("on", "off"):
            toggle = None
        if toggle is not None:
            desired = "on" if want_on else "off"
            label = toggle.get("text") or "toggle"
            current_state = (toggle.get("state") or "").lower()
            if not current_state:
                if norm(toggle.get("text", "")) in ("bat", "on"):
                    current_state = "on"
                elif norm(toggle.get("text", "")) in ("tat", "off"):
                    current_state = "off"
            if current_state == desired:
                return PlanAction(action="VERIFY", planner="rules", confidence=0.85,
                                  expected_state=f"{label} {desired.upper()}",
                                  thought=f"{label} already {desired}")
            return PlanAction(action="CLICK", target_element_id=toggle["element_id"],
                              planner="rules", confidence=0.85,
                              expected_state=f"{label} {desired.upper()}",
                              thought=f"toggle [{toggle['element_id']}] {label} -> {desired}")
        # "bat/mo X" where X is a screen or a button (e.g. "mo Settings", "phat nhac")

    # default: click the best-matching interactable element
    target = _best_match(q, elements,
                         types=("tab", "button", "toggle", "list_item", "input", "icon"),
                         required=True)
    assert target is not None
    label = target.get("text") or target.get("type")
    return PlanAction(action="CLICK", target_element_id=target["element_id"],
                      planner="rules", confidence=0.7,
                      expected_state=None,
                      thought=f"click [{target['element_id']}] {label!r}")


def _plan_value_seek(q: str, instruction: str,
                     elements: list[dict[str, Any]]) -> PlanAction | None:
    """Intents that step a value toward a target with +/- buttons:
    temperature / fan / volume. Returns None when the intent does not apply."""
    is_temp = any(k in q for k in ("nhiet do", "temperature", "temp", " do c", "°"))
    is_fan = any(k in q for k in SYNONYMS["fan"])
    is_vol = any(k in q for k in SYNONYMS["volume"])
    inc = any(v in q for v in _INCREASE)
    dec = any(v in q for v in _DECREASE)
    setv = any(q.startswith(v) or f" {v} " in q for v in _SET_VERBS)
    if not (is_temp or ((is_fan or is_vol) and (inc or dec or setv))):
        return None
    if not (inc or dec or setv):
        return None

    m = NUM_RE.search(q)
    target_val = float(m.group(1).replace(",", ".")) if m else None

    if is_temp:
        side = "driver"
        if any(k in q for k in SYNONYMS["passenger"]):
            side = "passenger"
        value_el = _find_value_element(elements, kind="temp", side=side)
        step = 0.5
    elif is_fan:
        value_el = _find_value_element(elements, kind="fan")
        step = 1.0
    else:
        value_el = _find_value_element(elements, kind="volume")
        step = 1.0
    if value_el is None:
        raise TargetNotFound(instruction, "value display (temp/fan/volume)")

    current = _parse_number(value_el.get("text", ""))
    if setv and target_val is not None and current is not None:
        delta = target_val - current
        direction = "+" if delta > 0 else "-"
        repeat = int(round(abs(delta) / step))
        if repeat == 0:
            return PlanAction(action="VERIFY", planner="rules", confidence=0.9,
                              expected_state=_fmt_val(target_val, step),
                              thought=f"value already {current}")
        expected = _fmt_val(target_val, step)
    else:
        direction = "+" if inc else "-"
        repeat = int(target_val) if (target_val is not None and target_val <= 10) else 1
        expected = None

    btn = _plus_minus_button(elements, value_el, direction)
    if btn is None:
        raise TargetNotFound(instruction, f"'{direction}' button near value")
    return PlanAction(action="CLICK", target_element_id=btn["element_id"],
                      repeat=max(1, min(30, repeat)), planner="rules",
                      confidence=0.85, expected_state=expected,
                      thought=f"tap [{btn['element_id']}] '{direction}' x{max(1, repeat)} "
                              f"(current={current}, target={target_val})")


def _fmt_val(v: float, step: float) -> str:
    return f"{v:.1f}" if step == 0.5 else str(int(v))


def _parse_number(text: str) -> float | None:
    m = NUM_RE.search(text or "")
    return float(m.group(1).replace(",", ".")) if m else None


def _find_value_element(elements: list[dict[str, Any]], kind: str,
                        side: str = "driver") -> dict[str, Any] | None:
    """Locate the numeric display for temp/fan/volume.

    temp: text like '22.0'; when two seats exist pick by the nearest side label
    ('Driver'/'Passenger') or by screen half (driver = left half).
    fan/volume: text containing 'Fan N' / a bare integer next to a Volume label."""
    candidates = []
    for el in elements:
        text = norm(el.get("text", ""))
        if kind == "temp" and re.fullmatch(r"\d{2}([.,]\d)?", text):
            candidates.append(el)
        elif kind == "fan" and ("fan" in text and NUM_RE.search(text)):
            candidates.append(el)
        elif kind == "volume" and re.fullmatch(r"\d{1,2}", text):
            candidates.append(el)
    if not candidates:
        return None
    if kind == "temp" and len(candidates) > 1:
        if side == "driver":
            return min(candidates, key=lambda e: e["center"][0])
        return max(candidates, key=lambda e: e["center"][0])
    if kind == "volume" and len(candidates) > 1:
        vol_label = next((e for e in elements
                          if "volume" in norm(e.get("text", ""))), None)
        if vol_label is not None:
            return min(candidates,
                       key=lambda e: abs(e["center"][1] - vol_label["center"][1]))
    return candidates[0]


def _plus_minus_button(elements: list[dict[str, Any]], value_el: dict[str, Any],
                       direction: str) -> dict[str, Any] | None:
    """The +/- button in the same row as the value display, on the proper side."""
    vy = value_el["center"][1]
    vx = value_el["center"][0]
    best, best_dx = None, 1e9
    for el in elements:
        if norm(el.get("text", "")) != ("+" if direction == "+" else "-"):
            continue
        if abs(el["center"][1] - vy) > value_el["bbox"][3]:
            continue  # different row
        dx = el["center"][0] - vx
        if direction == "+" and dx <= 0:
            continue
        if direction == "-" and dx >= 0:
            continue
        if abs(dx) < best_dx:
            best, best_dx = el, abs(dx)
    return best


def _tail_after_verb(instruction: str, verbs: tuple[str, ...]) -> str:
    """'Nhap FPT Tower vao o tim kiem' -> 'FPT Tower' (best effort).

    The stop-word split runs on the NORMALIZED tail and the match position
    slices the raw tail - splitting the raw text against unaccented stop-words
    left 'vào' inside the typed value. Index-safe because norm() maps
    characters 1:1 (NFD combining marks removed, đ->d)."""
    q = norm(instruction)
    for v in verbs:
        idx = q.find(v)
        if idx < 0:
            continue
        tail_raw = instruction[idx + len(v):].strip()
        m = re.search(r"\b(vao|into|in|o)\b", norm(tail_raw))
        tail = tail_raw[:m.start()].strip() if m else tail_raw
        if tail:
            return tail.strip(" .,:\"'")
    return instruction


def concepts_in(q: str) -> list[str]:
    """Synonym concepts present in a normalized instruction, matched on WORD
    boundaries - plain substring matching made 'Phat nhac' activate concept
    'ac' (inside 'nhac') and click the AC toggle. Shared with the healer."""
    return [c for c, keys in SYNONYMS.items() if any(has_word(q, k) for k in keys)]


def _best_match(q: str, elements: list[dict[str, Any]],
                types: tuple[str, ...], required: bool) -> dict[str, Any] | None:
    """Fuzzy-match the instruction against element labels.

    Score = synonym-concept hits + token overlap + substring bonus + a small
    difflib ratio, with a prior for the preferred element types. Every textual
    containment test is word-boundary aware (see concepts_in). Below the
    acceptance threshold -> TargetNotFound (Self-Healing takes over)."""
    q_tokens = set(q.split())
    concepts = concepts_in(q)

    best, best_score = None, 0.0
    for el in elements:
        if not el.get("interactable"):
            continue
        text = norm(el.get("text", ""))
        key = norm(el.get("key") or "")
        score = 0.0
        for concept in concepts:
            # short concepts ('ac', 'go') must equal a whole token of the label;
            # longer ones may be substrings ('dark mode' in 'dark mode off').
            # The semantic key check stays substring: keys are ids like ac_toggle.
            if len(concept) <= 3:
                label_hit = concept in text.split()
            else:
                label_hit = concept in text or concept.split()[0] in text.split()
            if label_hit or concept.replace(" ", "_") in key:
                score += 2.0
        if text:
            t_tokens = set(text.split())
            overlap = q_tokens & t_tokens
            score += 1.2 * len(overlap)
            if len(text) >= 2 and has_word(q, text):
                score += 1.5
            score += 0.6 * difflib.SequenceMatcher(None, q, text).ratio()
        if el["type"] in types:
            score += 0.4
        if "toggle" in types and any(has_word(q, v) for v in ("bat", "tat", "mo", "enable", "disable", "on", "off")) and (el.get("type") == "toggle" or el.get("state") in ("on", "off") or norm(el.get("text", "")) in ("bat", "tat", "on", "off")):
            if (concepts and any(c in norm(el.get("text", "")) or c.replace(" ", "_") in key for c in concepts)) or norm(el.get("text", "")) in ("bat", "tat", "on", "off"):
                score += 1.2
        if score > best_score:
            best, best_score = el, score
    if best_score < 1.0:
        if required:
            raise TargetNotFound(q, q, f"(best score {best_score:.2f})")
        return None
    return best
