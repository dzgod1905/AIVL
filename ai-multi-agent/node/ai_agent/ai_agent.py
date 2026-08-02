"""AI Agent unit (category: ai_agent). Runs a prompt (system + user) from config.

Default is DUMMY: it does not call a real LLM, it echoes the resolved prompts and
returns a placeholder reply so downstream steps have text to reference.

If a key pool is configured (shared.config.AI_AGENT_KEYS, parsed from the
AI_AGENT_KEYS env JSON array) the agent makes a REAL model call instead. Keys are
tried spread-load: a random start index in the pool, then sequential fallback
through the rest. On ANY error for an entry (bad key, network, rate limit, empty
completion) it moves to the next key; if every key fails, or the pool is empty,
it uses the dummy reply, so a run never breaks.

A real success reports done=true on the first attempt (build_output sets
self.force_done, bypassing the dummy re-ask simulation); the `stuck` /
`simulate_incomplete` presets only affect the dummy path. The user prompt is the
step's rendered promptTemplate (orchestrator puts it in input["prompt"]); the
system prompt comes from config.system_prompt. Runs on queue:ai_agent.

Subclassing: override `call_entry` (or `call_anthropic` / `call_openai`) for a
different provider wire format, `resolve_prompts` for a different prompt source,
`dummy_output` for a different offline reply.
"""
from __future__ import annotations

import logging
import random
from typing import Any

import httpx

from shared import config as cfg
from node.base import BaseNode

log = logging.getLogger("node.ai_agent")


class AiAgentNode(BaseNode):
    NAME = "ai_agent"

    # Self-describing catalog entry. registry.py derives the /catalog listing,
    # queue routing, task map and category grouping from this (see
    # docs/adding-a-tool.md). id MUST equal NAME (and the task suffix node.<id>).
    SPEC = {
        "id": NAME,
        "name": "AI Agent",
        "category": "ai_agent",
        "description": "Run a prompt. Configure a system prompt and a user prompt.",
        "outputSchema": {"type": "object", "additionalProperties": True},
        "params": [
            {
                "key": "system_prompt",
                "label": "System prompt",
                "type": "text",
                "default": "",
                "placeholder": "You are a helpful assistant that...",
                "description": "Sets the assistant's role/behavior.",
            },
            {
                "key": "user_prompt",
                "label": "User prompt",
                "type": "text",
                "default": "",
                "required": True,
                "placeholder": "What should this agent do? Use {{step.output}} to insert an earlier step's result.",
                "description": "The instruction sent to the model. {{stepKey.output}} is replaced with that step's output at run time.",
            },
        ],
    }

    # AI-style tool: may report done=false before finishing, so ALWAYS_DONE stays
    # False; a real model reply sets self.force_done instead.

    # ---- prompts -----------------------------------------------------------

    def resolve_prompts(
        self, input_obj: dict[str, Any], conf: dict[str, Any]
    ) -> tuple[str, str]:
        """system prompt from config; user prompt resolved in priority order:
        rendered promptTemplate (input["prompt"]) -> session text the user typed
        (input["session_text"], when the step opted into it) -> config.user_prompt."""
        system_prompt = str(conf.get("system_prompt", "") or "")
        user_prompt = str(
            input_obj.get("prompt")
            or input_obj.get("session_text")
            or conf.get("user_prompt", "")
            or ""
        )
        return system_prompt, user_prompt

    # ---- provider calls ----------------------------------------------------

    def call_anthropic(self, entry: dict[str, Any], system_prompt: str, user_prompt: str) -> str:
        body: dict[str, Any] = {
            "model": entry["model"],
            "max_tokens": cfg.AI_AGENT_MAX_TOKENS,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        if system_prompt:
            body["system"] = system_prompt
        r = httpx.post(
            f"{entry['base_url']}/messages",
            headers={
                "x-api-key": entry["api_key"],
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json=body,
            timeout=cfg.AI_AGENT_HTTP_TIMEOUT,
        )
        r.raise_for_status()
        data = r.json()
        parts = [b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"]
        return "".join(parts).strip()

    def call_openai(self, entry: dict[str, Any], system_prompt: str, user_prompt: str) -> str:
        """OpenAI Chat Completions shape. Also covers OpenAI-compatible endpoints
        (Groq, OpenRouter, ...) via entry['base_url']."""
        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": user_prompt})
        r = httpx.post(
            f"{entry['base_url']}/chat/completions",
            headers={
                "authorization": f"Bearer {entry['api_key']}",
                "content-type": "application/json",
            },
            json={
                "model": entry["model"],
                "messages": messages,
                "max_tokens": cfg.AI_AGENT_MAX_TOKENS,
            },
            timeout=cfg.AI_AGENT_HTTP_TIMEOUT,
        )
        r.raise_for_status()
        data = r.json()
        return str(data["choices"][0]["message"]["content"]).strip()

    def call_entry(self, entry: dict[str, Any], system_prompt: str, user_prompt: str) -> str:
        if entry["provider"] == "anthropic":
            return self.call_anthropic(entry, system_prompt, user_prompt)
        return self.call_openai(entry, system_prompt, user_prompt)

    @staticmethod
    def spread_order(keys: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Random start index, then sequential fallback through the rest (strategy A:
        spread load across the pool without shared cross-worker state)."""
        if len(keys) <= 1:
            return list(keys)
        start = random.randrange(len(keys))
        return keys[start:] + keys[:start]

    # ---- output ------------------------------------------------------------

    def dummy_output(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        reply = f"[dummy AI reply] {user_prompt}".strip() if user_prompt else "[dummy AI reply]"
        return {
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "text": reply,
            "provider": "dummy",
            "model": None,
        }

    def build_output(
        self, input_obj: dict[str, Any], conf: dict[str, Any], attempt: int
    ) -> dict[str, Any]:
        system_prompt, user_prompt = self.resolve_prompts(input_obj, conf)

        keys = cfg.AI_AGENT_KEYS
        # Real call only when the pool is non-empty AND there is a prompt to send.
        if keys and user_prompt.strip():
            for entry in self.spread_order(keys):
                try:
                    text = self.call_entry(entry, system_prompt, user_prompt)
                    if not text:
                        raise ValueError("empty completion")
                    # real success = done on the first attempt (skip the dummy sim)
                    self.force_done = True
                    return {
                        "system_prompt": system_prompt,
                        "user_prompt": user_prompt,
                        "text": text,
                        "provider": entry["provider"],
                        "model": entry["model"],
                    }
                except Exception as exc:  # bad key / network / rate limit -> next key
                    log.warning("ai_agent key failed (%s/%s) -> next: %s",
                                entry["provider"], entry["model"], exc)

        # dummy path: empty pool, empty prompt, or every key failed
        return self.dummy_output(system_prompt, user_prompt)
