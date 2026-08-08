"""Self-Healing agent: what happens when a step does not go to plan.

Judging criterion 3 (adaptability) lives here. Four escalating tiers, each
cheaper strategies first, every attempt recorded as a heal_event so the report
can show WHERE the run adapted:

  T1  re-detect     perception retry: alternate detector backend + 1.5x
                    upscale (small-icon recovery, the Ferret-UI "any
                    resolution" idea in cheap form), then re-plan with rules.
  T2  text match    grounding retry: ignore element types/priors, locate any
                    element whose OCR text overlaps the instruction target.
  T3  VLM fallback  perception-by-LLM: send the Set-of-Marks IMAGE and ask a
                    multimodal model which mark to use (pure-VLM grounding is
                    a last resort by design - see solution benchmarks).
  T4  re-plan       reasoning retry: full LLM re-plan given the failure
                    context, or the rules engine with relaxed thresholds.

The navigator sequences these; each tier returns (PlanAction|None, heal_event).
"""
from __future__ import annotations

import logging
from typing import Any

from PIL import Image

from vision import llm
from vision.detect import detect_elements
from vision.device import DeviceClient
from vision.ocr import attach_text
from vision.planner import concepts_in, has_word, norm, plan_rules
from vision.som import assign_marks, element_table
from vision.types import PlanAction, heal_event

log = logging.getLogger("vision.healer")


def tier1_redetect(
    device: DeviceClient,
    image: Image.Image,
    primary_backend: str,
    ocr_mode: str,
    instruction: str,
) -> tuple[PlanAction | None, list[dict[str, Any]] | None, dict[str, Any]]:
    """Alternate perception: another backend + upscaled pass, then rule re-plan.
    Returns (action, elements_used, heal_event)."""
    alternates = {"rtdetr": "heuristic", "heuristic": "oracle", "oracle": "heuristic"}
    alt = alternates.get(primary_backend, "oracle")
    tried: list[str] = []
    # never upscale for the oracle: it ignores the image and returns boxes in
    # NATIVE pixels - rescaling them back would divide real tap coordinates
    passes = ((alt, image),
              (primary_backend,
               image if primary_backend == "oracle" else _upscale(image)))
    for backend, img in passes:
        try:
            els, meta = detect_elements(img, device, mode=backend)
            if img is not image and meta["backend"] != "oracle":
                _rescale(els, img.width / image.width)  # back to native pixels
            if not els:
                tried.append(f"{backend}: 0 elements")
                continue
            oracle_els = _safe_oracle(device)
            els, _ = attach_text(image, els, ocr_mode, oracle_els)
            els = assign_marks(els)
            action = plan_rules(instruction, els)
            ev = heal_event(1, "re-detect",
                            f"backend={meta['backend']} scale={'1.5x' if img is not image else '1x'}"
                            f" -> {len(els)} elements, planned {action.action}", True)
            action.planner = "heal_t1"
            return action, els, ev
        except Exception as exc:  # tier must not raise (incl. TargetNotFound)
            tried.append(f"{backend}: {exc.__class__.__name__}")
    return None, None, heal_event(1, "re-detect", "; ".join(tried) or "no result", False)


def tier2_text_match(
    instruction: str, elements: list[dict[str, Any]],
) -> tuple[PlanAction | None, dict[str, Any]]:
    """Grounding by label only: any element whose text overlaps the target
    words - no type priors, no thresholds beyond 'shares a meaningful token'."""
    q = norm(instruction)
    q_tokens = {t for t in q.split() if len(t) > 1}
    concepts = concepts_in(q)  # word-boundary aware, shared with the planner
    best, best_hits = None, 0
    for el in elements:
        text = norm(el.get("text", ""))
        if not text:
            continue
        hits = sum(1 for t in q_tokens if has_word(text, t))
        hits += sum(2 for c in concepts
                    if has_word(text, c) or has_word(text, c.split()[0]))
        if hits > best_hits:
            best, best_hits = el, hits
    if best is None:
        return None, heal_event(2, "ocr-text-match", "no label overlaps target", False)
    action = PlanAction(action="CLICK", target_element_id=best["element_id"],
                        planner="heal_t2", confidence=0.5,
                        thought=f"text-match [{best['element_id']}] {best.get('text')!r}")
    return action, heal_event(
        2, "ocr-text-match",
        f"matched [{best['element_id']}] {best.get('text')!r} ({best_hits} hits)", True)


_T3_SYSTEM = """You see a screenshot of a car HMI where every UI element is
tagged with a red numbered badge (Set-of-Marks). Pick the ONE element to tap
for the given instruction. Reply with ONLY JSON:
{"element_id": <number>, "reason": "..."}"""


def tier3_vlm(
    instruction: str,
    som_image_b64: str | None,
    elements: list[dict[str, Any]],
) -> tuple[PlanAction | None, dict[str, Any]]:
    """Ask a multimodal LLM to ground visually. Needs keys + the SoM image."""
    if not llm.available() or not som_image_b64:
        return None, heal_event(3, "vlm-fallback", "no LLM keys or no SoM image", False)
    try:
        reply, model = llm.complete(
            _T3_SYSTEM, f"Instruction: {instruction}\n\nElements:\n{element_table(elements)}",
            image_b64=som_image_b64, max_tokens=300)
        data = llm.extract_json(reply)
        eid = int(data["element_id"])
        if eid not in {e["element_id"] for e in elements}:
            raise ValueError(f"model chose unknown id {eid}")
        action = PlanAction(action="CLICK", target_element_id=eid,
                            planner="heal_t3", confidence=0.6,
                            thought=str(data.get("reason", ""))[:200])
        return action, heal_event(3, "vlm-fallback",
                                  f"{model} chose [{eid}]", True)
    except Exception as exc:
        return None, heal_event(3, "vlm-fallback", f"{exc}", False)


_T4_SYSTEM = """You are the recovery Planner of a vision UI agent. The previous
attempt at this instruction FAILED. Choose a different approach on the CURRENT
screen: another element, a navigation step toward the right screen, a SWIPE to
reveal content, or VERIFY if the goal is already satisfied.
Reply with ONLY JSON:
{"thought": "...", "action": "CLICK|SWIPE|INPUT|WAIT|VERIFY",
 "target_element_id": <number|null>, "value": null,
 "swipe_direction": null, "repeat": 1, "expected_state": "...", "confidence": 0.5}"""


def tier4_replan(
    instruction: str,
    elements: list[dict[str, Any]],
    history: list[str],
    failure: str,
    exclude_element_id: int | None = None,
) -> tuple[PlanAction | None, dict[str, Any]]:
    """Full re-plan with the failure as context (LLM), else relaxed rules.
    exclude_element_id = the element whose click just failed verification;
    the offline fallback must not simply click it again."""
    if llm.available():
        try:
            user = (f"Instruction: {instruction}\nFailure: {failure}\n"
                    f"Recent actions:\n" + ("\n".join(history[-5:]) or "(none)") +
                    f"\n\nElements:\n{element_table(elements)}")
            reply, model = llm.complete(_T4_SYSTEM, user, max_tokens=500)
            data = llm.extract_json(reply)
            action = PlanAction(**{**data, "planner": "heal_t4"})
            ids = {e["element_id"] for e in elements}
            if action.action in ("CLICK", "INPUT") and action.target_element_id not in ids:
                raise ValueError(f"invalid element id {action.target_element_id}")
            return action, heal_event(4, "re-plan", f"{model}: {action.action}", True)
        except Exception as exc:
            log.info("t4 llm replan failed: %s", exc)
    # offline: most-confident labeled element that is not the one that failed
    candidates = [e for e in elements if e.get("interactable")
                  and e["element_id"] != exclude_element_id and e.get("text")]
    if not candidates:
        return None, heal_event(4, "re-plan", "no untried candidates", False)
    best = max(candidates, key=lambda e: e.get("confidence", 0))
    action = PlanAction(action="CLICK", target_element_id=best["element_id"],
                        planner="heal_t4", confidence=0.35,
                        thought=f"last-resort click [{best['element_id']}]")
    return action, heal_event(4, "re-plan",
                              f"rules last-resort [{best['element_id']}]", True)


# ---- helpers --------------------------------------------------------------

def _upscale(image: Image.Image, factor: float = 1.5) -> Image.Image:
    return image.resize((int(image.width * factor), int(image.height * factor)))


def _rescale(elements: list[dict[str, Any]], factor: float) -> None:
    for el in elements:
        el["bbox"] = [int(v / factor) for v in el["bbox"]]
        x, y, w, h = el["bbox"]
        el["center"] = [x + w // 2, y + h // 2]


def _safe_oracle(device: DeviceClient) -> list[dict[str, Any]]:
    try:
        return device.elements()
    except Exception:
        return []
