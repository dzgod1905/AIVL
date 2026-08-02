"""Step input assembly: session inputs, {{stepKey.output}} refs, prompt rendering.

The only module that knows HOW a step's input is composed. Reads a Run, never
mutates it, and does no I/O - so every substitution rule here is testable without
a broker, a worker or a database.
"""
from __future__ import annotations

import re
from typing import Any

from shared.schemas import StepSpec
from orchestrator.run_state import Run


def build_input(run: Run, spec: StepSpec) -> dict[str, Any]:
    """Build a step's input.

    Session inputs (the file/text the user supplied when starting the run) are
    opt-in PER STEP via config flags, so ANY tool can choose to receive them (not
    just ai_agent / testcase_reader):
      config.session_text -> the typed request text  -> input["session_text"]
      config.session_file -> the uploaded file        -> input["file"], input["file_b64"]
    A step that opts into neither starts from an empty input (plus any rendered
    prompt). {{stepKey.output}} variables resolve from earlier steps' outputs and
    are independent of the session input.
    """
    conf = spec.config or {}
    step_input: dict[str, Any] = {}

    # One `session` flag feeds the chat text AND file into the step (a tool uses
    # whichever it needs). A tool may instead declare a `take_input_from` param
    # set to "session" (e.g. testcase_reader's required source selector). Legacy
    # split flags still honored.
    if (
        conf.get("session")
        or conf.get("take_input_from") == "session"
        or conf.get("session_text")
        or conf.get("session_file")
    ):
        step_input["session_text"] = run.initial_input.get("request", "")
        step_input["file"] = run.initial_input.get("file")
        step_input["file_b64"] = run.initial_input.get("file_b64")

    # prompt rendering (ai_agent only): replace {{stepKey.output}}. The user
    # prompt comes from config.user_prompt (a declared param); legacy steps still
    # carry it in promptTemplate, which takes precedence if present.
    if spec.unitType == "ai_agent":
        template = spec.promptTemplate or str(conf.get("user_prompt") or "")
        if template:
            step_input["prompt"] = render_prompt(run, template)

    return step_input


def resolve_ref(run: Run, ref: str) -> Any:
    """Resolve one {{...}} reference against the run.

    ref like "parser.output" or "parser.output.summary". step_output[dep] IS the
    step's output, so a leading "output" segment refers to that root and is
    skipped rather than indexed into.
    """
    parts = ref.split(".")
    dep = parts[0]
    # session.text / session.file resolve from the run's initial chat input
    if dep == "session":
        sub = parts[1] if len(parts) > 1 else "text"
        if sub == "text":
            return run.initial_input.get("request", "")
        if sub == "file":
            return run.initial_input.get("file", "")
        return None
    val: Any = run.step_output.get(dep)
    rest = parts[1:]
    if rest and rest[0] == "output":
        rest = rest[1:]
    for p in rest:
        if isinstance(val, dict):
            val = val.get(p)
        else:
            val = None
            break
    return val


def render_prompt(run: Run, template: str) -> str:
    """Substitute every {{ ref }} in `template`; an unresolved ref renders empty."""

    def repl(m: "re.Match[str]") -> str:
        val = resolve_ref(run, m.group(1).strip())
        return str(val) if val is not None else ""

    return re.sub(r"\{\{\s*([^}]+?)\s*\}\}", repl, template)
