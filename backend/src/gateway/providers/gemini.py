"""Adapter for the Google Gemini API (generateContent)."""

from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..config import Deployment
from ..schemas import ChatRequest, ChatResult, StreamChunk, Usage, message_text
from .base import Provider, post_json, stream_sse

DEFAULT_BASE = "https://generativelanguage.googleapis.com/v1beta"

FINISH_REASONS = {"STOP": "stop", "MAX_TOKENS": "length", "SAFETY": "content_filter", "RECITATION": "content_filter"}


def _usage(meta: dict[str, Any] | None) -> Usage | None:
    if not meta:
        return None
    return Usage(int(meta.get("promptTokenCount") or 0), int(meta.get("candidatesTokenCount") or 0))


def _parse(data: dict[str, Any]) -> tuple[str, str | None]:
    candidates = data.get("candidates") or []
    if not candidates:
        return "", None
    cand = candidates[0]
    text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []))
    reason = cand.get("finishReason")
    return text, (FINISH_REASONS.get(reason, "stop") if reason else None)


class GeminiProvider(Provider):
    name = "gemini"

    def _url(self, dep: Deployment, stream: bool) -> str:
        base = (dep.api_base or DEFAULT_BASE).rstrip("/")
        action = "streamGenerateContent?alt=sse" if stream else "generateContent"
        return f"{base}/models/{dep.model}:{action}"

    def _headers(self, dep: Deployment) -> dict[str, str]:
        return {"x-goog-api-key": dep.api_key or "", "Content-Type": "application/json"}

    def _body(self, req: ChatRequest) -> dict[str, Any]:
        system_parts, contents = [], []
        for m in req.messages:
            text = message_text(m.content)
            if m.role == "system":
                system_parts.append(text)
            else:
                role = "model" if m.role == "assistant" else "user"
                contents.append({"role": role, "parts": [{"text": text}]})

        body: dict[str, Any] = {"contents": contents}
        if system_parts:
            body["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
        gen: dict[str, Any] = {}
        if req.temperature is not None:
            gen["temperature"] = req.temperature
        if req.top_p is not None:
            gen["topP"] = req.top_p
        if req.max_tokens:
            gen["maxOutputTokens"] = req.max_tokens
        if req.stop:
            gen["stopSequences"] = [req.stop] if isinstance(req.stop, str) else req.stop
        if gen:
            body["generationConfig"] = gen
        return body

    async def chat(self, client: httpx.AsyncClient, req: ChatRequest, dep: Deployment, timeout: float) -> ChatResult:
        self.check_key(dep)
        data = await post_json(client, self._url(dep, False), self._headers(dep), self._body(req), timeout)
        text, reason = _parse(data)
        usage = _usage(data.get("usageMetadata")) or Usage()
        return ChatResult(content=text, finish_reason=reason or "stop", usage=usage)

    async def stream(
        self, client: httpx.AsyncClient, req: ChatRequest, dep: Deployment, timeout: float
    ) -> AsyncIterator[StreamChunk]:
        self.check_key(dep)
        async for event in stream_sse(client, self._url(dep, True), self._headers(dep), self._body(req), timeout):
            text, reason = _parse(event)
            yield StreamChunk(text=text, finish_reason=reason, usage=_usage(event.get("usageMetadata")))
