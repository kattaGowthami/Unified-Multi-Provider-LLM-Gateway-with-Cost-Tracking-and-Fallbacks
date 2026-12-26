"""A fake provider for demos and tests: no API key, no network.

Options (set them on the model in config.yaml):
  fail_rate:   0.0-1.0, chance that a call fails (1.0 = always fails)
  fail_status: HTTP status used for failures (default 503)
  latency_ms:  simulated delay
  reply:       fixed reply text (default echoes the last user message)
  wrong_rate:  simulated quality: a chance of a "[wrong]" answer, either one number
               or per word in the prompt, e.g. {calculate: 0.4, default: 0.02}
  call_tools: true  answers with a call to the first tool, until a tool result arrives
  judge: true  acts as the judge of an experiment (it looks for "[wrong]")
"""

import asyncio
import hashlib
import random
from collections.abc import AsyncIterator

import httpx

from ..config import Deployment
from ..schemas import (
    ChatRequest,
    ChatResult,
    EmbeddingRequest,
    EmbeddingResult,
    StreamChunk,
    Usage,
    estimate_tokens,
    message_text,
)
from .base import Provider, ProviderError
from .tools import functions, make_call


def _wrong_rate(setting: float | dict[str, float], prompt: str) -> float:
    if isinstance(setting, dict):
        return next((r for word, r in setting.items() if word in prompt.lower()), setting.get("default", 0))
    return float(setting)


def _tool_call(req: ChatRequest, dep: Deployment) -> dict | None:
    if dep.options.get("call_tools") and functions(req) and req.messages[-1].role != "tool":
        return make_call("call_mock", functions(req)[0]["name"], "{}")
    return None


def _judge(prompt: str) -> str:
    a_bad, b_bad = ("[wrong]" in part for part in prompt.split("<answer_a_")[1].split("<answer_b_"))
    return "VERDICT: " + ("TIE" if a_bad == b_bad else "B" if a_bad else "A")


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
        if opts.get("judge"):
            reply = _judge(last_user)
        elif random.random() < _wrong_rate(opts.get("wrong_rate", 0), last_user):
            reply = f"[wrong] {reply}"
        prompt = "\n".join(message_text(m.content) for m in req.messages)
        return reply, Usage(estimate_tokens(prompt), estimate_tokens(reply))

    async def chat(self, client: httpx.AsyncClient, req: ChatRequest, dep: Deployment, timeout: float) -> ChatResult:
        reply, usage = await self._prepare(req, dep)
        if call := _tool_call(req, dep):
            return ChatResult(content="", usage=usage, tool_calls=[call], finish_reason="tool_calls")
        return ChatResult(content=reply, usage=usage)

    async def embed(
        self, client: httpx.AsyncClient, req: EmbeddingRequest, dep: Deployment, timeout: float
    ) -> EmbeddingResult:
        """Repeatable but meaningless vectors."""
        size = req.dimensions or 8
        vectors = [[b / 255 for b in hashlib.shake_256(t.encode()).digest(size)] for t in req.texts]
        return EmbeddingResult(vectors, Usage(sum(estimate_tokens(t) for t in req.texts)))

    async def stream(
        self, client: httpx.AsyncClient, req: ChatRequest, dep: Deployment, timeout: float
    ) -> AsyncIterator[StreamChunk]:
        reply, usage = await self._prepare(req, dep)
        if call := _tool_call(req, dep):
            yield StreamChunk(tool_calls=[{"index": 0, **call}])
            yield StreamChunk(finish_reason="tool_calls", usage=usage)
            return
        words = reply.split(" ")
        for i, word in enumerate(words):
            yield StreamChunk(text=word if i == 0 else " " + word)
            await asyncio.sleep(0.01)
        yield StreamChunk(finish_reason="stop", usage=usage)
