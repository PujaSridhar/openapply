"""A tiny client for any OpenAI-compatible chat API.

Works with OpenAI, Groq (free tier), Google Gemini (free tier), OpenRouter
free models, and local Ollama, so the tool can run at zero cost.
Every response is cached in the local database, and each run has a call
budget (llm.max_calls_per_run) so a bug can never run up a bill.
"""

from __future__ import annotations

import hashlib
import json
import re

import requests


class LLMError(RuntimeError):
    pass


class LLM:
    def __init__(self, settings: dict, db=None, session: requests.Session | None = None):
        self.base_url = settings["base_url"]
        self.model = settings["model"]
        self.api_key = settings.get("api_key", "")
        self.temperature = settings.get("temperature", 0.2)
        self.calls_left = settings.get("max_calls", 40)
        self.db = db
        self.session = session or requests.Session()

    def chat(self, system: str, user: str, cache_key: str | None = None, json_mode: bool = False,
             max_tokens: int = 1200) -> str:
        key = None
        if cache_key and self.db is not None:
            digest = hashlib.sha1(f"{self.model}|{system}|{user}".encode()).hexdigest()[:16]
            key = f"{cache_key}:{digest}"
            cached = self.db.cache_get(key)
            if cached is not None:
                return cached
        if self.calls_left <= 0:
            raise LLMError("model call budget for this run is used up (llm.max_calls_per_run)")
        self.calls_left -= 1
        body = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            r = self.session.post(f"{self.base_url}/chat/completions", json=body, headers=headers, timeout=90)
        except requests.RequestException as e:
            raise LLMError(f"could not reach the model: {e}") from e
        if r.status_code == 400 and json_mode:
            # Some providers/models don't support response_format; retry without it.
            body.pop("response_format", None)
            r = self.session.post(f"{self.base_url}/chat/completions", json=body, headers=headers, timeout=90)
        if r.status_code >= 400:
            raise LLMError(f"model API returned {r.status_code}: {r.text[:200]}")
        try:
            text = r.json()["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, ValueError) as e:
            raise LLMError("unexpected response from the model API") from e
        if key:
            self.db.cache_put(key, text)
        return text

    def json(self, system: str, user: str, cache_key: str | None = None, max_tokens: int = 1200) -> dict:
        text = self.chat(system, user, cache_key=cache_key, json_mode=True, max_tokens=max_tokens)
        return parse_json(text)


def parse_json(text: str) -> dict:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    else:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end != -1:
            text = text[start:end + 1]
    try:
        data = json.loads(text)
    except ValueError as e:
        raise LLMError("model did not return valid JSON") from e
    if not isinstance(data, dict):
        raise LLMError("model returned JSON that isn't an object")
    return data
