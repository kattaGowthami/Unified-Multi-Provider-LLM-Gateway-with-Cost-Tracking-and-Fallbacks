"""Adapter for the Anthropic Messages API (translates to/from the OpenAI format)."""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..config import Deployment
from ..schemas import ChatRequest, ChatResult, StreamChunk, Usage, message_text
from .base import Provider, post_json, stream_sse
from .tools import arguments, calls, functions, make_call, require_text, tool_choice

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
        require_text(req)
        system_parts: list[str] = []
        messages: list[dict[str, Any]] = []
        for m in req.messages:
            text = message_text(m.content)
            if m.role == "system":
                system_parts.append(text)
                continue
            role = "assistant" if m.role == "assistant" else "user"
            blocks: list[dict[str, Any]] = []
            if m.role == "tool":
                blocks = [{"type": "tool_result", "tool_use_id": (m.model_extra or {}).get("tool_call_id", ""),
                           "content": text}]
            elif calls(m):
                blocks = [{"type": "text", "text": text}] if text else []
                blocks += [{"type": "tool_use", "id": c["id"], "name": c["function"]["name"], "input": arguments(c)}
                           for c in calls(m)]
            # The Messages API wants alternating roles: merge consecutive turns.
            if not messages or messages[-1]["role"] != role:
                messages.append({"role": role, "content": blocks or text})
            elif not blocks and isinstance(messages[-1]["content"], str):
                messages[-1]["content"] += "\n\n" + text
            else:
                before = messages[-1]["content"]
                before = [{"type": "text", "text": before}] if isinstance(before, str) else before
                messages[-1]["content"] = before + (blocks or [{"type": "text", "text": text}])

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
        if tools := functions(req):
            body["tools"] = [{"name": f["name"], "description": f.get("description", ""),
                              "input_schema": f.get("parameters") or {"type": "object", "properties": {}}}
                             for f in tools]
            mode, name = tool_choice(req)
            body["tool_choice"] = {"type": "tool", "name": name} if name else {
                "type": {"required": "any", "none": "none"}.get(mode, "auto")}
        # temperature / top_p are not forwarded: current Claude models reject them.
        return body

    async def chat(self, client: httpx.AsyncClient, req: ChatRequest, dep: Deployment, timeout: float) -> ChatResult:
        self.check_key(dep)
        data = await post_json(client, self._url(dep), self._headers(dep), self._body(req, dep, False), timeout)
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        usage = data.get("usage") or {}
        return ChatResult(
            content=text,
            tool_calls=[make_call(b["id"], b["name"], json.dumps(b.get("input") or {}))
                        for b in data.get("content", []) if b.get("type") == "tool_use"],
            finish_reason=FINISH_REASONS.get(data.get("stop_reason") or "", "stop"),
            usage=Usage(int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)),
        )

    async def stream(
        self, client: httpx.AsyncClient, req: ChatRequest, dep: Deployment, timeout: float
    ) -> AsyncIterator[StreamChunk]:
        self.check_key(dep)
        input_tokens, tool_index = 0, -1
        async for event in stream_sse(client, self._url(dep), self._headers(dep), self._body(req, dep, True), timeout):
            kind = event.get("type")
            if kind == "message_start":
                input_tokens = int(event.get("message", {}).get("usage", {}).get("input_tokens") or 0)
            elif kind == "content_block_start" and event.get("content_block", {}).get("type") == "tool_use":
                tool_index += 1
                block = event["content_block"]
                yield StreamChunk(tool_calls=[{"index": tool_index, **make_call(block["id"], block["name"], "")}])
            elif kind == "content_block_delta":
                delta = event.get("delta", {})
                if delta.get("type") == "input_json_delta" and delta.get("partial_json"):
                    yield StreamChunk(tool_calls=[
                        {"index": tool_index, "function": {"arguments": delta["partial_json"]}}])
                if delta.get("type") == "text_delta":
                    yield StreamChunk(text=delta.get("text", ""))
            elif kind == "message_delta":
                output_tokens = int(event.get("usage", {}).get("output_tokens") or 0)
                reason = event.get("delta", {}).get("stop_reason")
                yield StreamChunk(
                    finish_reason=FINISH_REASONS.get(reason or "", "stop"),
                    usage=Usage(input_tokens, output_tokens),
                )
