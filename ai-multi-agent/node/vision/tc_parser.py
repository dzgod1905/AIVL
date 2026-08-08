"""Test Case Parser unit (category: vision) - the Parser agent.

Turns a real test case into the structured plan the navigator consumes:

    { goal, preconditions: [...], steps: [{id, instruction, expected}],
      expected_outcome, parser: llm|rules|excel }

Input sources, in priority order:
  1. an Excel file attached in the chat (the format test teams actually keep
     test cases in: a step column + optional expected/precondition columns)
  2. the chat text - sectioned (Title/Precondition/Steps with per-step
     Expected) or free-form prose
  3. the Test case config field

Uses the LLM key pool when available, deterministic parsing otherwise
(vision/parser_nl.py). Deterministic code tool -> done on the first attempt.
"""
from __future__ import annotations

from typing import Any

from shared.celery_app import celery_app
from node.base import run_step
from vision import parser_nl

NAME = "tc_parser"

SPEC = {
    "id": NAME,
    "name": "Test Case Parser",
    "category": "vision",
    "description": "Parse a natural-language test case into structured UI steps "
                   "(Parser agent of the Vision UI Navigation pipeline).",
    "outputSchema": {"type": "object", "additionalProperties": True},
    "defaults": {"timeoutSec": 90, "maxAttempts": 1},
    "params": [
        {
            "key": "take_input_from",
            "label": "Take input from",
            "type": "enum",
            "options": ["session", "config"],
            "default": "session",
            "required": True,
            "description": "'session' = the test case typed in the chat; "
                           "'config' = the Test case field below.",
        },
        {
            "key": "test_case",
            "label": "Test case",
            "type": "text",
            "default": "",
            "placeholder": "Mo Climate, bat AC, dat nhiet do ghe lai 22 do...",
            "description": "Used when 'Take input from' = config.",
        },
        {
            "key": "parser_mode",
            "label": "Parser engine",
            "type": "enum",
            "options": ["auto", "llm", "rules"],
            "default": "auto",
            "description": "auto = LLM when keys exist, else rule-based splitting.",
        },
    ],
}


def _build_output(input_obj: dict[str, Any], conf: dict[str, Any], attempt: int) -> dict[str, Any]:
    parsed = None
    source = "config"
    if conf.get("take_input_from") != "config":
        # attached Excel wins: it is the canonical test-case carrier
        file_b64 = input_obj.get("file_b64")
        filename = str(input_obj.get("file") or "")
        if file_b64 and (not filename or filename.lower().endswith((".xlsx", ".xlsm"))):
            parsed = parser_nl.parse_excel_test_suite(str(file_b64), filename)
            if not parsed:
                parsed = parser_nl.parse_excel_test_case(str(file_b64), filename)
            if parsed is not None:
                source = f"excel:{filename or 'upload'}"
                if parsed.get("is_suite"):
                    parsed["source"] = source
                    return parsed
        if parsed is None and input_obj.get("session_text"):
            source = "session"
    if parsed is None:
        text = (str(conf.get("test_case", "") or "")
                if conf.get("take_input_from") == "config"
                else str(input_obj.get("session_text")
                         or conf.get("test_case", "") or ""))
        parsed = parser_nl.parse_test_case(
            text, mode=str(conf.get("parser_mode", "auto")))
        parsed["raw_input"] = text
    parsed["source"] = source
    parsed["step_count"] = len(parsed.get("steps", []))
    parsed["precondition_count"] = len(parsed.get("preconditions", []))
    return parsed


@celery_app.task(name="node.tc_parser")
def run(payload: dict[str, Any]) -> dict[str, Any]:
    return run_step(NAME, payload, _build_output, always_done=True)
