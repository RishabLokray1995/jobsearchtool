"""Provider-agnostic LLM access via LiteLLM.

Configure with env vars:
  JOBSEARCH_SMART_MODEL  (default anthropic/claude-sonnet-5-5)  — API discovery / DOM decisions
  JOBSEARCH_FAST_MODEL   (default anthropic/claude-haiku-5-5)   — bulk job scoring
plus whatever key the provider needs (ANTHROPIC_API_KEY, OPENAI_API_KEY, ...).
Any LiteLLM model string works, e.g. "openai/gpt-4o-mini", "ollama/llama3.1".
"""
from __future__ import annotations

import json
import os
import re
from typing import Any

SMART_MODEL = os.environ.get("JOBSEARCH_SMART_MODEL", "anthropic/claude-sonnet-5-5")
FAST_MODEL = os.environ.get("JOBSEARCH_FAST_MODEL", "anthropic/claude-haiku-5-5")


class LLMUnavailable(RuntimeError):
    pass


class LLM:
    def __init__(self, smart_model: str = SMART_MODEL, fast_model: str = FAST_MODEL):
        self.smart_model = smart_model
        self.fast_model = fast_model
        self.calls = 0
        self.disabled_reason = ""
        try:
            import litellm  # noqa: F401  (import is slow; keep it lazy)

            litellm.suppress_debug_info = True
            self._litellm = litellm
        except ImportError as e:  # pragma: no cover
            self.disabled_reason = f"litellm not installed: {e}"
            return
        for m in {smart_model, fast_model}:
            if m.startswith("ollama"):
                continue
            env = litellm.validate_environment(model=m)
            if not env.get("keys_in_environment", True):
                self.disabled_reason = f"missing {', '.join(env.get('missing_keys', []))} for {m}"
                return

    @property
    def available(self) -> bool:
        return not self.disabled_reason

    def chat(self, messages: list[dict], smart: bool = True, max_tokens: int = 4000, **kw) -> str:
        if not self.available:
            raise LLMUnavailable(self.disabled_reason)
        model = self.smart_model if smart else self.fast_model
        self.calls += 1
        resp = self._litellm.completion(model=model, messages=messages, max_tokens=max_tokens,
                                        temperature=0, **kw)
        return resp.choices[0].message.content or ""

    def json(self, system: str, user: str, smart: bool = True, max_tokens: int = 4000) -> Any:
        """Ask for a JSON answer; tolerant of code fences / stray prose. One repair retry."""
        messages = [{"role": "system", "content": system + "\nRespond with JSON only, no prose."},
                    {"role": "user", "content": user}]
        text = self.chat(messages, smart=smart, max_tokens=max_tokens)
        try:
            return extract_json(text)
        except ValueError:
            messages += [{"role": "assistant", "content": text},
                         {"role": "user", "content": "That was not valid JSON. Reply with the JSON only."}]
            return extract_json(self.chat(messages, smart=smart, max_tokens=max_tokens))


def extract_json(text: str) -> Any:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # fall back to the outermost {...} or [...]
    for open_, close in (("{", "}"), ("[", "]")):
        start, end = text.find(open_), text.rfind(close)
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                continue
    raise ValueError(f"no JSON found in LLM output: {text[:200]!r}")
