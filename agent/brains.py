"""Deterministic brains: used by the test suite and for offline dry runs."""
from __future__ import annotations

import json

from .llm import BaseLLM


class ScriptedBrain(BaseLLM):
    """A fake model that replays a fixed plan, one JSON action per turn.

    It exercises the exact same protocol and tool layer as a real model, so the
    machinery can be tested with no API key and no network.
    """

    name = "scripted"

    def __init__(self, actions: list):
        self.actions = list(actions)
        self.seen_observations: list[str] = []

    def chat(self, system: str, messages: list, temperature: float = 0.0) -> str:
        for msg in messages:
            if msg.get("role") == "user" and str(msg.get("content", "")).startswith("OBSERVATION:"):
                text = str(msg["content"])
                if not self.seen_observations or self.seen_observations[-1] != text:
                    self.seen_observations.append(text)
        if self.actions:
            return json.dumps(self.actions.pop(0), ensure_ascii=False)
        return json.dumps({"final": "done"}, ensure_ascii=False)
