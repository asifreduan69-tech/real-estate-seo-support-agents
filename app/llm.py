"""Gemini API wrapper with retry backoff, JSON extraction, and prompt-injection wrapping."""

from __future__ import annotations

import json
import re
import time
from typing import Any, Optional

from app.config import PROJECT_ROOT, Settings, get_settings


def load_prompt(filename: str) -> str:
    return (PROJECT_ROOT / "prompts" / filename).read_text(encoding="utf-8")


def wrap_untrusted(tag: str, text: str) -> str:
    safe = text.replace(f"</{tag}>", f"[/{tag}]")
    return f"<{tag}>\n{safe}\n</{tag}>"


def _extract_json(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    else:
        brace = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if brace:
            cleaned = brace.group(0)
    return json.loads(cleaned)


class LLMClient:
    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self._client = None

    @property
    def is_configured(self) -> bool:
        return bool(self.settings.gemini_api_key and not self.settings.gemini_api_key.startswith("your_"))

    def _get_client(self):
        if self._client is None:
            if not self.is_configured:
                raise RuntimeError("GEMINI_API_KEY is not configured in .env")
            from google import genai

            self._client = genai.Client(api_key=self.settings.gemini_api_key)
        return self._client

    def complete_json(self, system_prompt: str, user_payload: str, max_retries: int = 3) -> dict[str, Any]:
        from google.genai import types

        client = self._get_client()
        last_err: Optional[Exception] = None
        for attempt in range(max_retries):
            try:
                resp = client.models.generate_content(
                    model=self.settings.llm_model,
                    contents=user_payload,
                    config=types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        temperature=0.1,
                        response_mime_type="application/json",
                    ),
                )
                return _extract_json(resp.text or "{}")
            except Exception as exc:
                last_err = exc
                msg = str(exc)
                if ("429" in msg or "503" in msg or "RESOURCE_EXHAUSTED" in msg or "UNAVAILABLE" in msg) and attempt < max_retries - 1:
                    time.sleep(2 ** (attempt + 1))
                    continue
                raise
        raise RuntimeError(f"Gemini call failed after {max_retries} attempts: {last_err}")
