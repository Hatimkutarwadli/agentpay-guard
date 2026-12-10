"""Text → vector. Gemini in real use, a deterministic fake in tests.

Gemini embeddings are asked for at 768 dimensions (decision C, DESIGN D7.3). At any size other
than the full 3072 they come back NOT unit length (measured: ~0.59), so we normalise them here.
After that, cosine similarity is just a dot product and pgvector's cosine distance behaves.

A document and a question are embedded differently (taskType RETRIEVAL_DOCUMENT vs
RETRIEVAL_QUERY): the model is trained so a question lands near the passage that answers it.
"""

import hashlib
import math
import re
from dataclasses import dataclass
from typing import Literal, Protocol

import httpx

from app.compiler.llm import LLMUnavailable

Task = Literal["document", "query"]
_TASK = {"document": "RETRIEVAL_DOCUMENT", "query": "RETRIEVAL_QUERY"}
BATCH = 100  # Gemini's batchEmbedContents limit per request


class Embedder(Protocol):
    dim: int

    async def embed(self, texts: list[str], task: Task) -> list[list[float]]: ...


def normalise(v: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in v))
    if norm == 0:
        raise ValueError("zero vector")
    return [x / norm for x in v]


@dataclass
class GeminiEmbedder:
    http: httpx.AsyncClient
    api_key: str
    model: str
    dim: int = 768
    base_url: str = "https://generativelanguage.googleapis.com/v1beta"

    async def embed(self, texts: list[str], task: Task) -> list[list[float]]:
        out: list[list[float]] = []
        for start in range(0, len(texts), BATCH):
            out.extend(await self._batch(texts[start : start + BATCH], task))
        return out

    async def _batch(self, texts: list[str], task: Task) -> list[list[float]]:
        body = {
            "requests": [
                {
                    "model": f"models/{self.model}",
                    "content": {"parts": [{"text": t}]},
                    "taskType": _TASK[task],
                    "outputDimensionality": self.dim,
                }
                for t in texts
            ]
        }
        try:
            r = await self.http.post(
                f"{self.base_url}/models/{self.model}:batchEmbedContents",
                json=body,
                headers={"x-goog-api-key": self.api_key},
            )
        except httpx.HTTPError as exc:
            raise LLMUnavailable(f"network error: {type(exc).__name__}") from None
        if r.status_code == 429:
            raise LLMUnavailable("rate limited by Gemini (free tier); try again in a minute")
        if r.status_code >= 400:
            raise LLMUnavailable(f"Gemini returned HTTP {r.status_code}")
        try:
            vectors = [e["values"] for e in r.json()["embeddings"]]
        except (ValueError, KeyError, TypeError):
            raise LLMUnavailable("Gemini returned no usable embeddings") from None
        if len(vectors) != len(texts) or any(len(v) != self.dim for v in vectors):
            raise LLMUnavailable("Gemini returned embeddings of the wrong shape")
        return [normalise(v) for v in vectors]


_WORD = re.compile(r"[a-z0-9]+")
_STOP = set(
    "a an the of to in on for and or is are be by at as it this that with from can i my".split()
)


@dataclass
class FakeEmbedder:
    """Bag of words hashed into `dim` buckets, then normalised. Texts that share words point
    the same way, so vector search behaves sensibly in tests, with no network. Plural "s" is
    dropped so "refunds" matches "refund"."""

    dim: int = 768
    calls: int = 0

    async def embed(self, texts: list[str], task: Task) -> list[list[float]]:
        self.calls += 1
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        for word in _WORD.findall(text.lower()):
            if word in _STOP:
                continue
            word = word[:-1] if len(word) > 3 and word.endswith("s") else word
            h = int.from_bytes(hashlib.sha256(word.encode()).digest()[:8], "big")
            v[h % self.dim] += 1.0
        if not any(v):
            v[0] = 1.0
        return normalise(v)


def to_pgvector(v: list[float]) -> str:
    """pgvector's text format, '[0.1,0.2,...]', so no extra Python package is needed."""
    return "[" + ",".join(f"{x:.7g}" for x in v) + "]"
