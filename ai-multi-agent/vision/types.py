"""Shared vocabulary for the vision pipeline.

Everything that crosses an agent boundary is a plain JSON-serializable dict
(Celery tasks serialize JSON), built by the helpers here so the shape stays
consistent. PlanAction is validated with pydantic because it comes back from an
LLM and MUST be guardrailed before execution.
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator


def truthy(v: Any) -> bool:
    """Config values arrive as bool (builder checkbox) or string (env/REST)."""
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def iou(a: list[int] | tuple[int, ...], b: list[int] | tuple[int, ...]) -> float:
    """Intersection-over-union of two [x, y, w, h] boxes (0..1)."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    union = aw * ah + bw * bh - inter
    return inter / union if union else 0.0


def element(
    mark_id: int,
    etype: str,
    text: str,
    bbox: list[int],
    confidence: float,
    source: str,
    key: str | None = None,
    state: str | None = None,
    text_source: str = "none",
    interactable: bool | None = None,
) -> dict[str, Any]:
    """One detected UI element (the unit of grounding).

    mark_id     Set-of-Marks number the LLM refers to (never raw coordinates).
    source      which detector produced the box: rtdetr | heuristic | oracle.
    text_source where the label came from: ocr | oracle | detector | none.
    key         semantic id when the oracle knows it (e.g. "ac_toggle").
    """
    x, y, w, h = (int(v) for v in bbox)
    if interactable is None:
        interactable = etype in ("button", "toggle", "tab", "list_item", "input", "icon")
    return {
        "element_id": mark_id,
        "type": etype,
        "text": text or "",
        "bbox": [x, y, w, h],
        "center": [x + w // 2, y + h // 2],
        "confidence": round(float(confidence), 3),
        "interactable": interactable,
        "state": state,
        "key": key,
        "source": source,
        "text_source": text_source,
    }


class PlanAction(BaseModel):
    """The planner's decision for one instruction step.

    Grounding contract: `target_element_id` indexes the CURRENT detected
    element list (Set-of-Marks). The planner never emits pixel coordinates -
    that is what keeps LLM hallucination out of the control path. The Literal
    fields below ARE the canonical action/direction space: anything an LLM
    returns outside them fails validation and falls back to the rule engine.
    """
    thought: str = ""
    action: Literal["CLICK", "SWIPE", "INPUT", "WAIT", "VERIFY", "DONE"]
    target_element_id: Optional[int] = None
    value: Optional[str] = None                       # INPUT text / WAIT ms
    swipe_direction: Optional[Literal["up", "down", "left", "right"]] = None
    repeat: int = Field(default=1, ge=1, le=30)       # e.g. N x tap "+" to reach a temp
    expected_state: Optional[str] = None              # what should be true after
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    planner: str = "rules"                            # rules | llm | heal_t<N>

    @field_validator("action", mode="before")
    @classmethod
    def _upper(cls, v: Any) -> Any:
        return str(v).strip().upper() if isinstance(v, str) else v


def heal_event(tier: int, name: str, detail: str, success: bool) -> dict[str, Any]:
    return {"tier": tier, "name": name, "detail": detail, "success": success}


def verify_result(passed: bool, confidence: float, checks: list[dict[str, Any]],
                  method: str) -> dict[str, Any]:
    return {
        "passed": passed,
        "confidence": round(confidence, 3),
        "method": method,
        "checks": checks,
    }


def check(name: str, passed: bool, detail: str) -> dict[str, Any]:
    return {"name": name, "passed": passed, "detail": detail}
