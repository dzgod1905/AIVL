"""UI Navigator unit (category: vision) - the agent loop.

Executes a test case on the device: per step capture -> detect -> plan ->
tap/swipe/type -> verify -> self-heal. Returns the full execution log
(actions, verification checks, heal events, screenshot paths + thumbnails,
metrics with completion rate).

Input priority:
  1. rendered prompt (wire "{{parse.output}}" from a tc_parser step),
  2. the session text (single-step workflows: type the test case in the chat),
  3. the Test case config field.

Give this step a generous Timeout in the builder (>= 300s): one run is many
device round-trips plus optional LLM calls. Internal robustness (retries,
healing) lives inside the unit, so it completes in a single attempt.
"""
from __future__ import annotations

import json
from typing import Any

from shared.celery_app import celery_app
from vision.navigator import run_navigation

NAME = "ui_navigator"

SPEC = {
    "id": NAME,
    "name": "UI Navigator (Vision Agent)",
    "category": "vision",
    "description": "Run a test case on the device: detect -> plan -> execute -> "
                   "verify with 4-tier self-healing. The core of challenge #7.",
    "outputSchema": {"type": "object", "additionalProperties": True},
    # one navigation run is many device round-trips (+ optional LLM calls);
    # internal retries/healing live inside, so one attempt with a long timeout.
    "defaults": {"timeoutSec": 600, "maxAttempts": 1},
    "params": [
        {
            "key": "user_prompt",
            "label": "Test case / parsed plan",
            "type": "text",
            "default": "",
            "required": True,
            "placeholder": "{{parse.output}} - or type a test case directly",
            "description": "Usually the tc_parser step's output variable; a raw "
                           "natural-language test case also works.",
        },
        {
            "key": "session",
            "label": "Also read the chat message",
            "type": "boolean",
            "default": True,
            # required so the builder always materializes it: the engine only
            # feeds session_text when the key EXISTS in the step config, and a
            # single-step navigator workflow depends on it
            "required": True,
            "description": "Use the session text as the test case when no "
                           "prompt/plan is wired in.",
        },
        {
            "key": "detector",
            "label": "Detector backend",
            "type": "enum",
            "options": ["auto", "rtdetr", "heuristic", "oracle"],
            "default": "auto",
            "required": True,
        },
        {
            "key": "ocr",
            "label": "OCR backend",
            "type": "enum",
            "options": ["auto", "paddle", "tesseract", "oracle", "off"],
            "default": "auto",
        },
        {
            "key": "planner",
            "label": "Planner engine",
            "type": "enum",
            "options": ["auto", "llm", "rules"],
            "default": "auto",
            "description": "auto = LLM with rule guardrails when keys exist.",
        },
        {
            "key": "verify",
            "label": "Verification",
            "type": "enum",
            "options": ["full", "vision", "off"],
            "default": "full",
            "description": "full = vision diff + text + vehicle signal (VHAL).",
        },
        {
            "key": "self_healing",
            "label": "Self-healing",
            "type": "boolean",
            "default": True,
        },
        {
            "key": "chaos",
            "label": "Chaos (adaptability demo)",
            "type": "enum",
            "options": ["off", "theme", "layout"],
            "default": "off",
            "description": "Flips the UI theme/layout mid-run to demonstrate "
                           "self-healing live.",
        },
        {
            "key": "stop_on_failure",
            "label": "Stop on first failure",
            "type": "boolean",
            "default": False,
        },
        {
            "key": "reset_device",
            "label": "Reset device state first",
            "type": "boolean",
            "default": True,
        },
        {
            "key": "max_steps",
            "label": "Max steps",
            "type": "number",
            "default": 12,
            "description": "Steps beyond this are recorded as skipped (the run "
                           "then reports Failed, never a silent 100%).",
        },
        {
            "key": "settle_ms",
            "label": "UI settle poll (ms)",
            "type": "number",
            "default": 300,
            "description": "Poll interval while waiting for the UI to stop "
                           "changing after each action.",
        },
    ],
}


def _resolve_test_case(input_obj: dict[str, Any], conf: dict[str, Any]) -> Any:
    """Prompt (possibly the JSON of a parsed plan) > session text > config."""
    raw = str(input_obj.get("prompt") or "").strip()
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                # rendered "{{parse.output}}" carries the full parser output
                return data
        except json.JSONDecodeError:
            pass
        return raw
    return str(input_obj.get("session_text") or conf.get("user_prompt") or "")


def _make_emit(run_id: str | None, step_key: str | None):
    if not run_id or not step_key:
        return (lambda d: None), (lambda a, s: None)
    try:
        from orchestrator.events import bus
    except Exception:
        return (lambda d: None), (lambda a, s: None)

    def emit(detail: str) -> None:
        try:
            bus.emit(run_id, {"type": "step_progress",
                              "stepKey": step_key, "detail": detail})
        except Exception:
            pass
            
    def emit_agent(sub_agent: str, status: str, detail: str = "") -> None:
        try:
            bus.emit(run_id, {"type": "sub_agent_status",
                              "stepKey": step_key, "subAgent": sub_agent, "status": status, "detail": detail})
        except Exception:
            pass
            
    return emit, emit_agent


def _build_output(input_obj: dict[str, Any], conf: dict[str, Any],
                  emit=None, emit_agent=None) -> dict[str, Any]:
    test_case = _resolve_test_case(input_obj, conf)
    if not test_case:
        return {"final_outcome": "Failed", "error": "no test case provided",
                "steps": [], "metrics": {"total_steps": 0, "succeeded": 0,
                                         "failed": 0, "completion_rate": 0.0}}
    
    if test_case.get("is_suite"):
        mega_steps = []
        metrics_sum = {"total_steps": 0, "succeeded": 0, "failed": 0, "heal_attempts": 0, "steps_saved_by_healing": 0, "wall_time_s": 0.0, "latency_sum": 0}
        last_dir = None
        for idx, tc in enumerate(test_case.get("testcases", [])):
            res = run_navigation(tc, conf, emit=emit, emit_agent=emit_agent)
            
            # Inject a visual header for the frontend
            tc_title = tc.get("goal") or f"Test Case {idx+1}"
            mega_steps.append({
                "index": f"--- {tc_title} ---",
                "instruction": "",
                "status": "suite_header",
                "expected": "",
                "hidden": False
            })
            mega_steps.extend(res.get("steps", []))
            
            m = res.get("metrics", {})
            metrics_sum["total_steps"] += m.get("total_steps", 0)
            metrics_sum["succeeded"] += m.get("succeeded", 0)
            metrics_sum["failed"] += m.get("failed", 0)
            metrics_sum["heal_attempts"] += m.get("heal_attempts", 0)
            metrics_sum["steps_saved_by_healing"] += m.get("steps_saved_by_healing", 0)
            metrics_sum["wall_time_s"] += m.get("wall_time_s", 0.0)
            metrics_sum["latency_sum"] += (m.get("avg_step_latency_ms", 0) * m.get("total_steps", 0))
            if res.get("artifacts_dir"):
                last_dir = res.get("artifacts_dir")

        if metrics_sum["total_steps"] > 0:
            metrics_sum["completion_rate"] = round((metrics_sum["succeeded"] / metrics_sum["total_steps"]) * 100, 1)
            metrics_sum["avg_step_latency_ms"] = round(metrics_sum["latency_sum"] / metrics_sum["total_steps"], 1)

        import os
        return {
            "goal": "Test Suite Execution",
            "final_outcome": "Success" if metrics_sum.get("completion_rate") == 100 else "Failed",
            "metrics": metrics_sum,
            "steps": mega_steps,
            "artifacts_dir": last_dir or "",
            "run_name": os.path.basename(last_dir) if last_dir else ""
        }

    return run_navigation(test_case, conf, emit=emit, emit_agent=emit_agent)


@celery_app.task(name="node.ui_navigator")
def run(payload: dict[str, Any]) -> dict[str, Any]:
    # Not run_step(): the navigator needs the payload's runId/stepKey (for the
    # progress emitter), which the shared helper does not pass through. The
    # returned shape stays identical to run_step's.
    input_obj = payload.get("input", {}) or {}
    conf = payload.get("config", {}) or {}
    emit, emit_agent = _make_emit(payload.get("runId"), payload.get("stepKey"))
    output = _build_output(input_obj, conf, emit, emit_agent)
    return {"input": input_obj, "agent": NAME, "done": True,
            "attempt": int(payload.get("attempt", 1)), "output": output}
