"""OpenAI-compatible endpoints: point any OpenAI SDK at http://localhost:8000/v1."""

import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ..auth import Caller, get_caller
from ..config import Deployment
from ..pricing import compute_cost
from ..router import AllDeploymentsFailedError, Attempt, UnknownModelError
from ..schemas import ChatRequest, Usage, estimate_tokens, message_text

router = APIRouter(prefix="/v1", tags=["openai"])


def _gateway_headers(dep: Deployment, cost: float | None, fallback: bool, attempts: int) -> dict[str, str]:
    headers = {
        "x-gateway-model": dep.name,
        "x-gateway-deployment": dep.label,
        "x-gateway-fallback": str(fallback).lower(),
        "x-gateway-attempts": str(attempts),
    }
    if cost is not None:
        headers["x-gateway-cost"] = f"{cost:.8f}"
    return headers


def _record(
    request: Request,
    caller: Caller,
    req: ChatRequest,
    started: float,
    *,
    dep: Deployment | None = None,
    usage: Usage | None = None,
    attempts: list[Attempt] | None = None,
    fallback: bool = False,
    error: str | None = None,
) -> float:
    """Saves one request to the log, charges the key, and returns the cost."""
    gw = request.app.state.gw
    usage = usage or Usage()
    cost = compute_cost(dep, usage) if dep and not error else 0.0
    gw.db.log_request(
        key_id=caller.key_id,
        key_name=caller.key_name,
        model_requested=req.model,
        model_used=dep.name if dep else None,
        deployment=dep.label if dep else None,
        provider=dep.provider if dep else None,
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens,
        cost=cost,
        latency_ms=int((time.perf_counter() - started) * 1000),
        status="error" if error else "success",
        error=error,
        fallback_used=int(fallback),
        attempts=len(attempts or []) + (0 if error else 1),
        stream=int(req.stream),
    )
    if caller.key_id and cost:
        gw.db.add_spend(caller.key_id, cost)
    return cost


def _fill_usage(req: ChatRequest, usage: Usage | None, text: str) -> Usage:
    """Estimates token counts if the provider did not report them."""
    usage = usage or Usage()
    if not usage.prompt_tokens:
        usage.prompt_tokens = estimate_tokens("\n".join(message_text(m.content) for m in req.messages))
    if not usage.completion_tokens:
        usage.completion_tokens = estimate_tokens(text)
    return usage


def _error_body(message: str, err_type: str, code: int, **extra: Any) -> dict[str, Any]:
    return {"error": {"message": message, "type": err_type, "code": code, **extra}}


@router.get("/models")
async def list_models(request: Request, caller: Caller = Depends(get_caller)):
    gw = request.app.state.gw
    names = [n for n in gw.config.model_names() if caller.can_use(n)]
    return {"object": "list", "data": [{"id": n, "object": "model", "owned_by": "gateway"} for n in names]}


@router.post("/chat/completions")
async def chat_completions(req: ChatRequest, request: Request, caller: Caller = Depends(get_caller)):
    gw = request.app.state.gw
    if not caller.can_use(req.model):
        raise HTTPException(403, f"This key may not use model {req.model!r}.")
    if req.fallbacks:
        req.fallbacks = [m for m in req.fallbacks if caller.can_use(m)]

    started = time.perf_counter()
    try:
        if req.stream:
            route = await gw.router.stream(req)
        else:
            result = await gw.router.complete(req)
    except UnknownModelError as e:
        raise HTTPException(404, str(e)) from e
    except AllDeploymentsFailedError as e:
        _record(request, caller, req, started, attempts=e.attempts, error=str(e))
        # Pass through client-side errors (bad request, rate limit); anything else is a bad gateway.
        status = e.status_code if e.status_code in (400, 422, 429) else 502
        return JSONResponse(
            _error_body(str(e), "all_deployments_failed", status, attempts=[a.__dict__ for a in e.attempts]),
            status_code=status,
        )

    request_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
    created = int(time.time())

    if not req.stream:
        usage = _fill_usage(req, result.result.usage, result.result.content)
        cost = _record(
            request, caller, req, started,
            dep=result.deployment, usage=usage, attempts=result.attempts, fallback=result.fallback_used,
        )
        body = {
            "id": request_id,
            "object": "chat.completion",
            "created": created,
            "model": result.deployment.name,
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": result.result.content},
                "finish_reason": result.result.finish_reason,
            }],
            "usage": {
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "total_tokens": usage.total_tokens,
            },
            "gateway": {
                "deployment": result.deployment.label,
                "cost": cost,
                "fallback_used": result.fallback_used,
                "attempts": len(result.attempts) + 1,
            },
        }
        headers = _gateway_headers(result.deployment, cost, result.fallback_used, len(result.attempts) + 1)
        return JSONResponse(body, headers=headers)

    dep = route.deployment

    def sse(payload: dict[str, Any]) -> str:
        return f"data: {json.dumps(payload)}\n\n"

    def chunk(delta: dict[str, Any], finish: str | None = None) -> dict[str, Any]:
        return {
            "id": request_id, "object": "chat.completion.chunk", "created": created, "model": dep.name,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }

    async def events() -> AsyncIterator[str]:
        text_parts: list[str] = []
        usage: Usage | None = None
        finish = "stop"
        error: str | None = None
        try:
            yield sse(chunk({"role": "assistant", "content": ""}))
            async for c in route.chunks:
                if c.usage:
                    usage = c.usage
                if c.finish_reason:
                    finish = c.finish_reason
                if c.text:
                    text_parts.append(c.text)
                    yield sse(chunk({"content": c.text}))
        except Exception as e:  # provider died mid-stream: we can no longer fall back
            error = f"Stream interrupted: {e}"
            yield sse(_error_body(error, "stream_error", 502))
        finally:
            full = "".join(text_parts)
            usage = _fill_usage(req, usage, full)
            cost = _record(
                request, caller, req, started,
                dep=dep, usage=usage, attempts=route.attempts, fallback=route.fallback_used, error=error,
            )
        if error is None:
            yield sse(chunk({}, finish))
            final = chunk({}, None)
            final["choices"] = []
            final["usage"] = {
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "total_tokens": usage.total_tokens,
            }
            final["gateway"] = {
                "deployment": dep.label, "cost": cost,
                "fallback_used": route.fallback_used, "attempts": len(route.attempts) + 1,
            }
            yield sse(final)
        yield "data: [DONE]\n\n"

    headers = _gateway_headers(dep, None, route.fallback_used, len(route.attempts) + 1)
    headers["Cache-Control"] = "no-cache"
    return StreamingResponse(events(), media_type="text/event-stream", headers=headers)
