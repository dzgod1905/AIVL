"""LLM access for the vision agents (Planner, Parser, Self-Healing tier 3/4).

Reuses the same key pool the ai_agent unit reads (shared.config.AI_AGENT_KEYS:
provider anthropic|openai, spread-load with sequential fallback). Adds what the
vision pipeline needs on top of ai_agent's text path:
  - optional image input (base64 PNG) -> multimodal calls for the Set-of-Marks
    planner and the tier-3 VLM healing fallback;
  - strict-JSON extraction with balanced-brace scanning, because every planner
    reply must parse into a validated PlanAction before it may touch the device.

No usable key / all keys failing raises LLMUnavailable; callers degrade to the
deterministic rule-based path, so a run NEVER dies because of a missing key.
"""
from __future__ import annotations

import json
import logging
import random
import re
from typing import Any

import httpx

from shared import config as cfg

log = logging.getLogger("vision.llm")


class LLMUnavailable(RuntimeError):
    """No key pool, or every key in the pool failed."""


def available() -> bool:
    return bool(cfg.AI_AGENT_KEYS)


def _spread_order(keys: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(keys) <= 1:
        return list(keys)
    start = random.randrange(len(keys))
    return keys[start:] + keys[:start]


def _anthropic(entry: dict[str, Any], system: str, user: str,
               image_b64: str | None, max_tokens: int) -> str:
    content: list[dict[str, Any]] = []
    if image_b64:
        content.append({"type": "image", "source": {
            "type": "base64", "media_type": "image/png", "data": image_b64}})
    content.append({"type": "text", "text": user})
    body: dict[str, Any] = {
        "model": entry["model"],
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": content}],
    }
    if system:
        body["system"] = system
    r = httpx.post(
        f"{entry['base_url']}/messages",
        headers={"x-api-key": entry["api_key"],
                 "anthropic-version": "2023-06-01",
                 "content-type": "application/json"},
        json=body, timeout=cfg.AI_AGENT_HTTP_TIMEOUT)
    r.raise_for_status()
    data = r.json()
    return "".join(b.get("text", "") for b in data.get("content", [])
                   if b.get("type") == "text").strip()


def _openai(entry: dict[str, Any], system: str, user: str,
            image_b64: str | None, max_tokens: int) -> str:
    if image_b64 and "groq" not in entry["base_url"].lower():
        user_content: Any = [
            {"type": "image_url",
             "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
            {"type": "text", "text": user},
        ]
    else:
        user_content = user
    messages: list[dict[str, Any]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": user_content})
    r = httpx.post(
        f"{entry['base_url']}/chat/completions",
        headers={"authorization": f"Bearer {entry['api_key']}",
                 "content-type": "application/json"},
        json={"model": entry["model"], "messages": messages,
              "max_tokens": max_tokens},
        timeout=cfg.AI_AGENT_HTTP_TIMEOUT)
    r.raise_for_status()
    return str(r.json()["choices"][0]["message"]["content"]).strip()


def complete(system: str, user: str, image_b64: str | None = None,
             max_tokens: int | None = None) -> tuple[str, str]:
    """Run one completion over the key pool. Returns (text, "provider/model").
    Raises LLMUnavailable if the pool is empty or every key fails."""
    keys = cfg.AI_AGENT_KEYS
    if not keys:
        raise LLMUnavailable("AI_AGENT_KEYS is empty")
    mt = max_tokens or cfg.AI_AGENT_MAX_TOKENS
    last: Exception | None = None
    for entry in _spread_order(keys):
        try:
            fn = _anthropic if entry["provider"] == "anthropic" else _openai
            text = fn(entry, system, user, image_b64, mt)
            if not text:
                raise ValueError("empty completion")
            return text, f"{entry['provider']}/{entry['model']}"
        except Exception as exc:
            last = exc
            log.warning("vision llm key failed (%s/%s) -> next: %s",
                        entry["provider"], entry["model"], exc)
    raise LLMUnavailable(f"all keys failed: {last}")


def extract_json(text: str) -> dict[str, Any]:
    """Pull the first JSON object out of a completion (handles ```json fences
    and leading prose). Raises ValueError when nothing parses."""
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fenced:
        return json.loads(fenced.group(1))
    start = text.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(text)):
            c = text[i]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except json.JSONDecodeError:
                        break
        start = text.find("{", start + 1)
    raise ValueError(f"no JSON object found in: {text[:200]!r}")
