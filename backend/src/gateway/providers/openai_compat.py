"""Adapter for OpenAI and every API that copies its format
(Groq, OpenRouter, Together, Mistral, DeepSeek, Ollama, vLLM, LM Studio...)."""

from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..config import Deployment
from ..schemas import ChatRequest, ChatResult, EmbeddingRequest, EmbeddingResult, StreamChunk, Usage
from .base import Provider, ProviderError, post_json, stream_sse

DEFAULT_BASES = {
    "openai": "https://api.openai.com/v1",
    "groq": "https://api.groq.com/openai/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "together": "https://api.together.xyz/v1",
    "mistral": "https://api.mistral.ai/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "ollama": "http://localhost:11434/v1",
}


def _usage(data: dict[str, Any] | None) -> Usage | None:
    if not data:
        return None
    return Usage(int(data.get("prompt_tokens") or 0), int(data.get("completion_tokens") or 0))


class OpenAICompatProvider(Provider):
    def __init__(self, name: str):
        self.name = name
        # Ollama and generic local servers usually need no key.
        self.requires_api_key = name not in ("ollama", "openai_compatible")

    def _url(self, dep: Deployment, path: str = "/chat/completions") -> str:
        base = dep.api_base or DEFAULT_BASES.get(self.name)
        if not base:
            raise ProviderError(f"{dep.label}: api_base is required", status_code=400, retryable=False)
        return base.rstrip("/") + path

    def _headers(self, dep: Deployment) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if dep.api_key:
            headers["Authorization"] = f"Bearer {dep.api_key}"
        return headers

    def _body(self, req: ChatRequest, dep: Deployment, stream: bool) -> dict[str, Any]:
        body = req.model_dump(exclude_none=True, exclude={"fallbacks", "stream"})
        for message in body["messages"]:  # Gemini's private data; other providers reject it
            for call in message.get("tool_calls") or []:
                call.pop("extra_content", None)
        body["model"] = dep.model
        body["stream"] = stream
        if stream:
            body["stream_options"] = {"include_usage": True}
        return body

    async def chat(self, client: httpx.AsyncClient, req: ChatRequest, dep: Deployment, timeout: float) -> ChatResult:
        self.check_key(dep)
        data = await post_json(client, self._url(dep), self._headers(dep), self._body(req, dep, False), timeout)
        try:
            choice = data["choices"][0]
        except (KeyError, IndexError) as e:
            raise ProviderError(f"Unexpected response from {dep.label}: {data}", status_code=502) from e
        message = choice.get("message") or {}
        return ChatResult(
            content=message.get("content") or "",
            tool_calls=message.get("tool_calls") or [],
            finish_reason=choice.get("finish_reason") or "stop",
            usage=_usage(data.get("usage")) or Usage(),
        )

    async def stream(
        self, client: httpx.AsyncClient, req: ChatRequest, dep: Deployment, timeout: float
    ) -> AsyncIterator[StreamChunk]:
        self.check_key(dep)
        async for event in stream_sse(client, self._url(dep), self._headers(dep), self._body(req, dep, True), timeout):
            usage = _usage(event.get("usage"))
            choices = event.get("choices") or []
            if choices:
                choice = choices[0]
                yield StreamChunk(
                    text=(choice.get("delta") or {}).get("content") or "",
                    tool_calls=(choice.get("delta") or {}).get("tool_calls") or [],
                    finish_reason=choice.get("finish_reason"),
                    usage=usage,
                )
            elif usage:
                yield StreamChunk(usage=usage)

    async def embed(
        self, client: httpx.AsyncClient, req: EmbeddingRequest, dep: Deployment, timeout: float
    ) -> EmbeddingResult:
        self.check_key(dep)
        body: dict[str, Any] = {"model": dep.model, "input": req.texts}
        if req.dimensions:
            body["dimensions"] = req.dimensions
        data = await post_json(client, self._url(dep, "/embeddings"), self._headers(dep), body, timeout)
        items = sorted(data.get("data") or [], key=lambda d: d.get("index", 0))
        return EmbeddingResult([d["embedding"] for d in items], _usage(data.get("usage")) or Usage())
