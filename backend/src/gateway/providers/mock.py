"""A fake provider for demos and tests: no API key, no network.

Options (set them on the model in config.yaml):
  fail_rate:   0.0-1.0, chance that a call fails (1.0 = always fails)
  fail_status: HTTP status used for failures (default 503)
  latency_ms:  simulated delay
  reply:       fixed reply text (default echoes the last user message)
"""

import asyncio
import random
from collections.abc import AsyncIterator

import httpx

from ..config import Deployment
from ..schemas import ChatRequest, ChatResult, StreamChunk, Usage, estimate_tokens, message_text
from .base import Provider, ProviderError


class MockProvider(Provider):
    name = "mock"
    requires_api_key = False

    async def _prepare(self, req: ChatRequest, dep: Deployment) -> tuple[str, Usage]:
        opts = dep.options
        if opts.get("latency_ms"):
            await asyncio.sleep(float(opts["latency_ms"]) / 1000)
        if random.random() < float(opts.get("fail_rate", 0)):
            status = int(opts.get("fail_status", 503))
            raise ProviderError(f"Mock failure from {dep.label} (HTTP {status})", status_code=status)

        last_user = next((message_text(m.content) for m in reversed(req.messages) if m.role == "user"), "")
        reply = opts.get("reply") or f"[{dep.model}] You said: {last_user}"
        prompt = "\n".join(message_text(m.content) for m in req.messages)
        return reply, Usage(estimate_tokens(prompt), estimate_tokens(reply))

    async def chat(self, client: httpx.AsyncClient, req: ChatRequest, dep: Deployment, timeout: float) -> ChatResult:
        reply, usage = await self._prepare(req, dep)
        return ChatResult(content=reply, usage=usage)

    async def stream(
        self, client: httpx.AsyncClient, req: ChatRequest, dep: Deployment, timeout: float
    ) -> AsyncIterator[StreamChunk]:
        reply, usage = await self._prepare(req, dep)
        words = reply.split(" ")
        for i, word in enumerate(words):
            yield StreamChunk(text=word if i == 0 else " " + word)
            await asyncio.sleep(0.01)
        yield StreamChunk(finish_reason="stop", usage=usage)
