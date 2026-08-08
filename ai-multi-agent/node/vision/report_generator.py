"""Report Generator unit (category: vision) - the Report agent.

Consumes a ui_navigator run log (wire "{{navigate.output}}") and produces the
four challenge-required outputs: a self-contained report.html + report.md in
the run's artifacts folder, and a compact summary (final outcome, completion
rate, failed steps + root causes) as the step output.
"""
from __future__ import annotations

import ast
import json
from typing import Any

from shared.celery_app import celery_app
from node.base import run_step
from vision.reporter import build_report
from vision.types import truthy

NAME = "report_generator"

SPEC = {
    "id": NAME,
    "name": "Report Generator",
    "category": "vision",
    "description": "Aggregate a UI Navigator run into the judge-required report "
                   "(HTML + Markdown with screenshots, completion rate, root causes).",
    "outputSchema": {"type": "object", "additionalProperties": True},
    "defaults": {"timeoutSec": 120, "maxAttempts": 1},
    "params": [
        {
            "key": "user_prompt",
            "label": "Navigator output",
            "type": "text",
            "default": "",
            "required": True,
            "placeholder": "{{navigate.output}}",
            "description": "The ui_navigator step's output variable.",
        },
        {
            "key": "use_llm_summary",
            "label": "LLM executive summary",
            "type": "boolean",
            "default": True,
            "description": "Polish the summary with the LLM key pool when available.",
        },
    ],
}


def _parse_nav(raw: str) -> dict[str, Any] | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        pass
    try:  # legacy prompt rendering (Python repr) still parses safely
        data = ast.literal_eval(raw)
        return data if isinstance(data, dict) else None
    except (ValueError, SyntaxError):
        return None


def _build_output(input_obj: dict[str, Any], conf: dict[str, Any], attempt: int) -> dict[str, Any]:
    nav = _parse_nav(str(input_obj.get("prompt") or ""))
    if nav is None:
        return {"error": "no navigator output wired in "
                         "(set the prompt to {{<navigator step>.output}})"}
    return build_report(nav, use_llm_summary=truthy(conf.get("use_llm_summary", True)))


@celery_app.task(name="node.report_generator")
def run(payload: dict[str, Any]) -> dict[str, Any]:
    return run_step(NAME, payload, _build_output, always_done=True)
