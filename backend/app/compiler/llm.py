"""The LLM behind the Policy Compiler: one function, "give me JSON for this prompt".

Gemini is called through its REST API with httpx (already a dependency) rather than the
google-genai SDK: it is one HTTP request, tests fake it with a plain class or an
httpx.MockTransport, and there is no SDK version churn to track (DESIGN D5.3).

The LLM only ever PROPOSES. Whatever comes back is a string that the compiler validates
strictly; nothing here can store or activate a policy.
"""

from dataclasses import dataclass
from typing import Any, Protocol

import httpx


class LLMUnavailable(Exception):
    """No usable answer: not configured, network error, rate limit, or a refusal/empty reply."""


class LLM(Protocol):
    async def generate_json(self, system: str, user: str, schema: dict[str, Any]) -> str:
        """Return the model's raw text, which should be JSON matching `schema`."""
        ...


@dataclass
class GeminiLLM:
    http: httpx.AsyncClient
    api_key: str
    model: str
    base_url: str = "https://generativelanguage.googleapis.com/v1beta"

    async def generate_json(self, system: str, user: str, schema: dict[str, Any]) -> str:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseJsonSchema": schema,
                "temperature": 0,
            },
        }
        try:
            r = await self.http.post(
                f"{self.base_url}/models/{self.model}:generateContent",
                json=body,
                # Header, not ?key=: a URL can end up in logs, a header usually doesn't.
                headers={"x-goog-api-key": self.api_key},
            )
        except httpx.HTTPError as exc:
            raise LLMUnavailable(f"network error: {type(exc).__name__}") from None
        if r.status_code == 429:
            raise LLMUnavailable("rate limited by Gemini (free tier); try again in a minute")
        if r.status_code >= 400:
            # Only the status: the error body may echo the request (our prompt).
            raise LLMUnavailable(f"Gemini returned HTTP {r.status_code}")
        try:
            candidate = r.json()["candidates"][0]
            finish = candidate.get("finishReason", "STOP")
            text = "".join(p.get("text", "") for p in candidate["content"]["parts"])
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise LLMUnavailable("Gemini returned no usable answer") from None
        if finish != "STOP":
            # Cut short (MAX_TOKENS) or blocked (SAFETY...): an outage, not a bad answer, so
            # it's never scored or reported as the compiler rejecting the mandate.
            raise LLMUnavailable(f"Gemini stopped early ({finish})")
        return text
