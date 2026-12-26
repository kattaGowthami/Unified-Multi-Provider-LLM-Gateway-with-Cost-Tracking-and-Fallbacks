"""Adapter for the Google Gemini API (generateContent)."""

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..config import Deployment
from ..schemas import ChatRequest, ChatResult, EmbeddingRequest, EmbeddingResult, StreamChunk, Usage, message_text
from .base import Provider, post_json, stream_sse
from .tools import arguments, calls, functions, make_call, require_text, tool_choice

DEFAULT_BASE = "https://generativelanguage.googleapis.com/v1beta"

FINISH_REASONS = {"STOP": "stop", "MAX_TOKENS": "length", "SAFETY": "content_filter", "RECITATION": "content_filter"}


def _usage(meta: dict[str, Any] | None) -> Usage | None:
    if not meta:
        return None
    output = int(meta.get("candidatesTokenCount") or 0) + int(meta.get("thoughtsTokenCount") or 0)  # both are billed
    return Usage(int(meta.get("promptTokenCount") or 0), output)


def _parse(data: dict[str, Any], first_index: int = 0) -> tuple[str, str | None, list[dict[str, Any]]]:
    """(text, finish reason, tool calls)"""
    candidates = data.get("candidates") or []
    if not candidates:
        blocked = (data.get("promptFeedback") or {}).get("blockReason")
        return "", "content_filter" if blocked else None, []
    cand = candidates[0]
    parts = (cand.get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    tool_calls = []
    for p in parts:
        if fc := p.get("functionCall"):
            call = make_call(f"call_{uuid.uuid4().hex[:16]}", fc["name"], json.dumps(fc.get("args") or {}))
            if p.get("thoughtSignature"):  # Gemini wants this back in the next turn
                call["extra_content"] = {"google": {"thought_signature": p["thoughtSignature"]}}
            tool_calls.append({"index": first_index + len(tool_calls), **call})
    reason = cand.get("finishReason")
    finish = FINISH_REASONS.get(reason, "stop") if reason else None
    return text, "tool_calls" if tool_calls and finish == "stop" else finish, tool_calls


def _model_parts(text: str, tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = [{"text": text}] if text or not tool_calls else []
    for n, c in enumerate(tool_calls):
        part: dict[str, Any] = {"functionCall": {"name": c["function"]["name"], "args": arguments(c)}}
        signature = ((c.get("extra_content") or {}).get("google") or {}).get("thought_signature")
        if signature or n == 0:  # calls made by another provider have none: Google's documented placeholder
            part["thoughtSignature"] = signature or "skip_thought_signature_validator"
        parts.append(part)
    return parts


class GeminiProvider(Provider):
    name = "gemini"

    def _url(self, dep: Deployment, stream: bool) -> str:
        base = (dep.api_base or DEFAULT_BASE).rstrip("/")
        action = "streamGenerateContent?alt=sse" if stream else "generateContent"
        return f"{base}/models/{dep.model}:{action}"

    def _headers(self, dep: Deployment) -> dict[str, str]:
        return {"x-goog-api-key": dep.api_key or "", "Content-Type": "application/json"}

    def _body(self, req: ChatRequest) -> dict[str, Any]:
        require_text(req)
        system_parts, contents = [], []
        names: dict[str, str] = {}  # tool call id -> function name
        for m in req.messages:
            text = message_text(m.content)
            if m.role == "system":
                system_parts.append(text)
                continue
            role, parts = "user", [{"text": text}]
            if m.role == "assistant":
                role, parts = "model", _model_parts(text, calls(m))
                names |= {c["id"]: c["function"]["name"] for c in calls(m)}
            elif m.role == "tool":
                name = names.get((m.model_extra or {}).get("tool_call_id", ""), m.name or "tool")
                parts = [{"functionResponse": {"name": name, "response": {"result": text}}}]
                if contents and "functionResponse" in contents[-1]["parts"][0]:  # parallel calls: one turn
                    contents[-1]["parts"] += parts
                    continue
            contents.append({"role": role, "parts": parts})

        body: dict[str, Any] = {"contents": contents}
        if system_parts:
            body["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
        if tools := functions(req):
            body["tools"] = [{"functionDeclarations": [
                {"name": f["name"], "description": f.get("description", ""),
                 **({"parametersJsonSchema": f["parameters"]} if f.get("parameters") else {})} for f in tools]}]
            mode, name = tool_choice(req)
            config = {"mode": {"required": "ANY", "none": "NONE"}.get(mode, "AUTO")}
            if name:
                config["allowedFunctionNames"] = [name]
            body["toolConfig"] = {"functionCallingConfig": config}
        gen: dict[str, Any] = {}
        response_format = (req.model_extra or {}).get("response_format") or {}
        if response_format.get("type") in ("json_object", "json_schema"):
            gen["responseMimeType"] = "application/json"
            if schema := (response_format.get("json_schema") or {}).get("schema"):
                gen["responseJsonSchema"] = schema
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
        text, reason, tool_calls = _parse(data)
        for c in tool_calls:
            del c["index"]
        usage = _usage(data.get("usageMetadata")) or Usage()
        return ChatResult(content=text, finish_reason=reason or "stop", usage=usage, tool_calls=tool_calls)

    async def stream(
        self, client: httpx.AsyncClient, req: ChatRequest, dep: Deployment, timeout: float
    ) -> AsyncIterator[StreamChunk]:
        self.check_key(dep)
        seen = 0
        async for event in stream_sse(client, self._url(dep, True), self._headers(dep), self._body(req), timeout):
            text, reason, tool_calls = _parse(event, seen)
            seen += len(tool_calls)
            if reason == "stop" and seen:
                reason = "tool_calls"
            yield StreamChunk(text=text, finish_reason=reason, usage=_usage(event.get("usageMetadata")),
                              tool_calls=tool_calls)

    async def embed(
        self, client: httpx.AsyncClient, req: EmbeddingRequest, dep: Deployment, timeout: float
    ) -> EmbeddingResult:
        self.check_key(dep)
        size = {"outputDimensionality": req.dimensions} if req.dimensions else {}
        body = {"requests": [
            {"model": f"models/{dep.model}", "content": {"parts": [{"text": t}]}, **size} for t in req.texts]}
        base = (dep.api_base or DEFAULT_BASE).rstrip("/")
        data = await post_json(
            client, f"{base}/models/{dep.model}:batchEmbedContents", self._headers(dep), body, timeout)
        return EmbeddingResult([e["values"] for e in data.get("embeddings") or []])
