"""Adapter for the Anthropic Messages API (translates to/from the OpenAI format)."""

from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..config import Deployment
from ..schemas import ChatRequest, ChatResult, StreamChunk, Usage, message_text
from .base import Provider, post_json, stream_sse

DEFAULT_BASE = "https://api.anthropic.com/v1"
API_VERSION = "2023-06-01"
DEFAULT_MAX_TOKENS = 4096

FINISH_REASONS = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
    "refusal": "content_filter",
}


class AnthropicProvider(Provider):
    name = "anthropic"

    def _url(self, dep: Deployment) -> str:
        return (dep.api_base or DEFAULT_BASE).rstrip("/") + "/messages"

    def _headers(self, dep: Deployment) -> dict[str, str]:
        return {
            "x-api-key": dep.api_key or "",
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        }

    def _body(self, req: ChatRequest, dep: Deployment, stream: bool) -> dict[str, Any]:
        system_parts: list[str] = []
        messages: list[dict[str, str]] = []
        for m in req.messages:
            text = message_text(m.content)
            if m.role == "system":
                system_parts.append(text)
                continue
            role = "assistant" if m.role == "assistant" else "user"
            # The Messages API wants alternating roles: merge consecutive turns.
            if messages and messages[-1]["role"] == role:
                messages[-1]["content"] += "\n\n" + text
            else:
                messages.append({"role": role, "content": text})

        body: dict[str, Any] = {
            "model": dep.model,
            "messages": messages,
            "max_tokens": req.max_tokens or DEFAULT_MAX_TOKENS,
            "stream": stream,
        }
        if system_parts:
            body["system"] = "\n\n".join(system_parts)
        if req.stop:
            body["stop_sequences"] = [req.stop] if isinstance(req.stop, str) else req.stop
        # temperature / top_p are not forwarded: current Claude models reject them.
        return body

    async def chat(self, client: httpx.AsyncClient, req: ChatRequest, dep: Deployment, timeout: float) -> ChatResult:
        self.check_key(dep)
        data = await post_json(client, self._url(dep), self._headers(dep), self._body(req, dep, False), timeout)
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        usage = data.get("usage") or {}
        return ChatResult(
            content=text,
            finish_reason=FINISH_REASONS.get(data.get("stop_reason") or "", "stop"),
            usage=Usage(int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)),
        )

    async def stream(
        self, client: httpx.AsyncClient, req: ChatRequest, dep: Deployment, timeout: float
    ) -> AsyncIterator[StreamChunk]:
        self.check_key(dep)
        input_tokens = 0
        async for event in stream_sse(client, self._url(dep), self._headers(dep), self._body(req, dep, True), timeout):
            kind = event.get("type")
            if kind == "message_start":
                input_tokens = int(event.get("message", {}).get("usage", {}).get("input_tokens") or 0)
            elif kind == "content_block_delta":
                delta = event.get("delta", {})
                if delta.get("type") == "text_delta":
                    yield StreamChunk(text=delta.get("text", ""))
            elif kind == "message_delta":
                output_tokens = int(event.get("usage", {}).get("output_tokens") or 0)
                reason = event.get("delta", {}).get("stop_reason")
                yield StreamChunk(
                    finish_reason=FINISH_REASONS.get(reason or "", "stop"),
                    usage=Usage(input_tokens, output_tokens),
                )
