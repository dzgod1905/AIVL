"""BaseNode: the class every tool unit inherits from.

A node is one Celery task. On invoke it returns:
    { "input": <input received>, "agent": "<id>", "done": <bool>,
      "attempt": <int>, "output": {...} }

Subclass contract - declare two class attributes and override one method:

    class MyNode(BaseNode):
        NAME = "my_tool"                       # == SPEC["id"] == task suffix
        SPEC = {"id": NAME, ...}               # catalog entry (see _template.py)
        ALWAYS_DONE = True                     # deterministic code tool

        def build_output(self, input_obj, conf, attempt):
            return {...}

Then register the CLASS in node/registry.py (`_NODES`); the registry calls
`MyNode.as_task()`, which creates and registers the Celery task `node.<NAME>`.

Override points (all optional except build_output):
    build_output(input_obj, conf, attempt) -> the step's domain output.
    is_done(conf, attempt)                 -> completion rule (see below).
    run(payload)                           -> full envelope; override only for
                                              a node that must reshape it.

Done / re-ask semantics (dummy long-running simulation, exercised by the
orchestrator's re-ask-when-not-done loop):
    output contains "error"           -> NEVER done, whatever else is set. The
                                         envelope's `retryable` flag then tells
                                         the orchestrator whether to re-ask
                                         (AI tool) or fail at once (code tool).
    ALWAYS_DONE = True                -> deterministic tool, done on attempt 1.
    config.stuck = true               -> always done=false (verifies the
                                         maxAttempts/timeoutSec cutoff).
    config.simulate_incomplete = N    -> done=false for the first N attempts
                                         (default cfg.DEFAULT_SIMULATE_INCOMPLETE),
                                         then done=true.
    self.force_done = True            -> set from inside build_output when this
                                         particular invocation really finished
                                         (e.g. ai_agent got a real model reply),
                                         bypassing the dummy simulation.

One node instance is created per task invocation, so instance state
(`self.force_done`, any scratch attribute) is safe and never shared between runs.
"""
from __future__ import annotations

from typing import Any, Callable

from shared import config as cfg
from shared.celery_app import celery_app


class BaseNode:
    # Tool id. MUST equal SPEC["id"] and the Celery task suffix (node.<NAME>).
    NAME: str = ""
    # Self-describing catalog entry; registry.py derives every other table from
    # it. See node/_template.py for the full field reference.
    SPEC: dict[str, Any] = {}
    # True = deterministic code tool (parser/transform): done on the first
    # attempt. False = AI-style tool that may report done=false a bounded number
    # of times before finishing.
    ALWAYS_DONE: bool = False

    # cached Celery task, set by as_task()
    _task: Any = None
    # cached SPEC param defaults, built by param_defaults()
    _defaults: dict[str, Any] | None = None

    def __init__(self) -> None:
        # set to True inside build_output when this invocation genuinely
        # finished, regardless of the dummy simulation.
        self.force_done: bool = False
        # this invocation's output, kept so is_done() can look at it (an output
        # carrying an error is a failure, whatever the retry policy says).
        self._output: Any = None
        # provenance from the orchestrator: run_id / step_id / step_key /
        # workflow_id. Filled by run() from payload["meta"]; empty when the task
        # is invoked directly (tests, manual .apply()). A unit that persists rows
        # of its own uses it to key + de-duplicate them.
        self.meta: dict[str, Any] = {}

    # ---- config reading ----------------------------------------------------

    @classmethod
    def param_defaults(cls) -> dict[str, Any]:
        """SPEC param key -> its declared default. Built once per class."""
        if cls.__dict__.get("_defaults") is None:
            cls._defaults = {
                p["key"]: p.get("default") for p in cls.SPEC.get("params", [])
            }
        return cls.__dict__["_defaults"]

    def param(self, conf: dict[str, Any], key: str, fallback: Any = None) -> Any:
        """Read one config value, falling back to the default declared in SPEC.

        The builder only seeds params it SHOWS into a step's config, so a param
        the user never touched is simply absent; a plain `conf.get(key)` would
        then miss the default declared in SPEC["params"]. A key that IS present
        is returned as-is, including an empty string - clearing a field in the
        builder must not resurrect its default.
        """
        if key in conf:
            return conf[key]
        default = self.param_defaults().get(key, fallback)
        return fallback if default is None else default

    # ---- override points ---------------------------------------------------

    def build_output(
        self, input_obj: dict[str, Any], conf: dict[str, Any], attempt: int
    ) -> Any:
        """Shape this step's `output` (any JSON-serializable value).

        input_obj : the input the step received. Session inputs (the chat
                    file/text) are opt-in per step: a tool declares a source
                    param the engine recognizes (e.g. take_input_from="session")
                    or the step enables the `session` flag; input_obj then
                    carries session_text / file / file_b64. {{stepKey.output}}
                    variables are resolved upstream before the task runs.
        conf      : the user's per-step config (the SPEC params). Read with
                    conf.get(key, default).
        attempt   : 1-based attempt counter (only grows for AI-style re-asks).

        Default: echo the input, for a node that has no domain output yet.
        """
        return {
            "agent": self.NAME,
            "summary": f"{self.NAME} processed input (attempt {attempt})",
            "echo": input_obj,
        }

    def is_done(self, conf: dict[str, Any], attempt: int) -> bool:
        """Completion rule. See the module docstring for the presets."""
        # An output carrying "error" is a failure, whatever the retry policy is:
        # ALWAYS_DONE means "do not re-ask me", NOT "I always succeed". Without
        # this a mis-configured parser reports done and the run ends green with
        # the real error buried in output.error.
        if isinstance(self._output, dict) and self._output.get("error"):
            return False
        if self.ALWAYS_DONE or self.force_done:
            return True
        if bool(conf.get("stuck", False)):
            return False
        n_incomplete = int(
            conf.get("simulate_incomplete", cfg.DEFAULT_SIMULATE_INCOMPLETE)
        )
        return attempt > n_incomplete

    # ---- entry point -------------------------------------------------------

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Unpack the payload, build the output, wrap the envelope."""
        input_obj = payload.get("input", {}) or {}
        attempt = int(payload.get("attempt", 1))
        conf = payload.get("config", {}) or {}
        self.meta = payload.get("meta", {}) or {}

        # output first: build_output may set self.force_done for this invocation.
        output = self._output = self.build_output(input_obj, conf, attempt)

        return {
            "input": input_obj,
            "agent": self.NAME,
            "done": self.is_done(conf, attempt),
            # Whether done=false is worth a re-ask. A deterministic tool given
            # the same input produces the same answer, so re-asking it only
            # burns attempts; the orchestrator fails the step immediately.
            "retryable": not self.ALWAYS_DONE,
            "attempt": attempt,
            "output": output,
        }

    # ---- Celery wiring -----------------------------------------------------

    @classmethod
    def as_task(cls) -> Callable[[dict[str, Any]], dict[str, Any]]:
        """Create (once) and return the Celery task `node.<NAME>` for this class.

        Called by node/registry.py. A fresh instance per invocation keeps state
        out of the worker process.
        """
        if cls.__dict__.get("_task") is not None:
            return cls.__dict__["_task"]
        if not cls.NAME:
            raise ValueError(f"{cls.__name__} must set NAME")

        @celery_app.task(name=f"node.{cls.NAME}")
        def _run(payload: dict[str, Any]) -> dict[str, Any]:
            return cls().run(payload)

        cls._task = _run
        return _run
