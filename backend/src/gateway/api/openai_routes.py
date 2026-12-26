"""OpenAI-compatible endpoints: point any OpenAI SDK at http://localhost:8000/v1."""

import base64
import json
import math
import struct
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from ..auth import Caller, get_caller
from ..cache import CachedAnswer
from ..config import Deployment
from ..optimizer import Assignment
from ..pricing import compute_cost
from ..router import AllDeploymentsFailedError, Attempt, RouteResult, StreamRoute, UnknownModelError
from ..schemas import ChatRequest, EmbeddingRequest, Usage, estimate_tokens, fill_usage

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
    req: ChatRequest | EmbeddingRequest,
    started: float,
    *,
    dep: Deployment | None = None,
    usage: Usage | None = None,
    attempts: list[Attempt] | None = None,
    fallback: bool = False,
    error: str | None = None,
    saved_by_cache: float | None = None,
) -> float:
    """Saves one request to the log, charges the key, and returns the cost (0 for a cached answer)."""
    gw = request.app.state.gw
    usage = usage or Usage()
    cached = saved_by_cache is not None
    cost = compute_cost(dep, usage) if dep and not error and not cached else 0.0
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
        attempts=len(attempts or []) + (0 if error or cached else 1),
        stream=int(req.stream),
        cached=int(cached),
        cache_saved=saved_by_cache or 0.0,
    )
    if caller.key_id and cost:
        gw.db.add_spend(caller.key_id, cost)
    return cost


def _error_body(message: str, err_type: str, code: int, **extra: Any) -> dict[str, Any]:
    return {"error": {"message": message, "type": err_type, "code": code, **extra}}


def _was_tried(plan: Assignment, gw: Any, route: RouteResult | StreamRoute) -> bool:
    """True if the model the optimizer chose was really called and failed (not at a limit, not cooling down)."""
    labels = {d.label for d in gw.config.deployments_for(plan.model)}
    return any(a.deployment in labels and a.status_code != 429 for a in route.attempts)


def _cached_response(request: Request, caller: Caller, req: ChatRequest, hit: CachedAnswer):
    started = time.perf_counter()
    _record(request, caller, req, started, dep=hit.deployment, usage=hit.usage, saved_by_cache=hit.cost)
    base = {"id": f"chatcmpl-{uuid.uuid4().hex[:24]}", "created": int(time.time()), "model": hit.deployment.name}
    usage = {"prompt_tokens": hit.usage.prompt_tokens, "completion_tokens": hit.usage.completion_tokens,
             "total_tokens": hit.usage.total_tokens}
    info = {"deployment": hit.deployment.label, "cost": 0.0, "fallback_used": False, "attempts": 0, "cached": True}
    headers = _gateway_headers(hit.deployment, 0.0, False, 0) | {"x-gateway-cached": "true"}
    message = {"role": "assistant", "content": hit.content}
    if not req.stream:
        return JSONResponse({
            **base, "object": "chat.completion", "usage": usage, "gateway": info,
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        }, headers=headers)
    base["object"] = "chat.completion.chunk"
    events = [
        {**base, "choices": [{"index": 0, "delta": message, "finish_reason": None}]},
        {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        {**base, "choices": [], "usage": usage, "gateway": info},
    ]
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    return Response(body, media_type="text/event-stream", headers=headers | {"Cache-Control": "no-cache"})


@router.get("/models")
async def list_models(request: Request, caller: Caller = Depends(get_caller)):
    gw = request.app.state.gw
    names = [n for n in gw.config.model_names() if caller.can_use(n)]
    return {"object": "list", "data": [
        {"id": n, "object": "model", "owned_by": "gateway", "type": gw.config.deployments_for(n)[0].type}
        for n in names]}


def _admit(gw: Any, caller: Caller, model: str, kind: str) -> None:
    """Checks that this key may use the model now, and that the model does this kind of work."""
    if not caller.can_use(model):
        raise HTTPException(403, f"This key may not use model {model!r}.")
    deployments = gw.config.deployments_for(model)
    if deployments and deployments[0].type != kind:
        raise HTTPException(400, f"{model!r} is a model for {deployments[0].type}, not for {kind}.")
    if caller.key_id and (refusal := gw.key_limits.admit(caller.key_id, caller.rpm, caller.rpd)):
        raise HTTPException(429, refusal.reason, headers={"Retry-After": str(math.ceil(refusal.wait))})


def _failed(e: AllDeploymentsFailedError, trace: list[dict] | None = None) -> JSONResponse:
    # Pass through client-side errors (bad request, rate limit); anything else is a bad gateway.
    status = e.status_code if e.status_code in (400, 422, 429) else 502
    headers = {"Retry-After": str(math.ceil(e.retry_after))} if e.retry_after is not None else None
    return JSONResponse(
        _error_body(str(e), "all_deployments_failed", status, attempts=[a.__dict__ for a in e.attempts],
                    **({"trace": trace} if trace is not None else {})),
        status_code=status, headers=headers,
    )


@router.post("/embeddings")
async def embeddings(req: EmbeddingRequest, request: Request, caller: Caller = Depends(get_caller)):
    gw = request.app.state.gw
    _admit(gw, caller, req.model, "embedding")
    if not req.texts or not all(req.texts):
        raise HTTPException(400, "input must hold at least one text, and no empty ones.")
    if not gw.config.deployments_for(req.model):
        raise HTTPException(404, f"Model {req.model!r} is not configured.")
    started = time.perf_counter()
    try:
        route = await gw.router.embed(req)
    except AllDeploymentsFailedError as e:
        _record(request, caller, req, started, attempts=e.attempts, error=str(e))
        return _failed(e)
    usage = route.result.usage
    if not usage.prompt_tokens:
        usage = Usage(sum(estimate_tokens(t) for t in req.texts))
    dep = route.deployment
    cost = _record(request, caller, req, started, dep=dep, usage=usage, attempts=route.attempts)

    def encode(vector: list[float]) -> list[float] | str:
        if req.encoding_format == "float":
            return vector
        return base64.b64encode(struct.pack(f"<{len(vector)}f", *vector)).decode()  # the OpenAI SDK's default

    return JSONResponse({
        "object": "list", "model": dep.name,
        "data": [{"object": "embedding", "index": i, "embedding": encode(v)}
                 for i, v in enumerate(route.result.vectors)],
        "usage": {"prompt_tokens": usage.prompt_tokens, "total_tokens": usage.prompt_tokens},
        "gateway": {"deployment": dep.label, "cost": cost, "attempts": len(route.attempts) + 1},
    }, headers=_gateway_headers(dep, cost, False, len(route.attempts) + 1))


@router.post("/chat/completions")
async def chat_completions(req: ChatRequest, request: Request, caller: Caller = Depends(get_caller)):
    gw = request.app.state.gw
    if req.model == "auto":
        if not caller.default_model:
            raise HTTPException(400, "This key has no default model, so \"auto\" can't be used. Name a model.")
        req.model = caller.default_model
    _admit(gw, caller, req.model, "chat")
    want_trace = request.headers.get("x-gateway-trace", "").lower() == "on"

    cache_key = None
    if request.headers.get("x-gateway-cache", "").lower() != "off":
        cache_key = gw.cache.key(req, caller.key_id)
    if hit := gw.cache.get(cache_key):
        return _cached_response(request, caller, req, hit)

    # An experiment may send this request to a cheaper model. Clients can opt out or name the task type.
    plan = None
    if request.headers.get("x-gateway-optimize", "").lower() != "off":
        plan = gw.optimizer.assign(req, caller.can_use, caller.key_id, request.headers.get("x-gateway-task"))
    chain = plan.chain if plan else None

    started = time.perf_counter()
    try:
        if req.stream:
            route = await gw.router.stream(req, caller.can_use, chain)
        else:
            result = await gw.router.complete(req, caller.can_use, chain)
    except UnknownModelError as e:
        raise HTTPException(404, str(e)) from e
    except AllDeploymentsFailedError as e:
        _record(request, caller, req, started, attempts=e.attempts, error=str(e))
        return _failed(e, e.trace if want_trace else None)

    request_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
    created = int(time.time())

    if not req.stream:
        usage = fill_usage(req, result.result.usage, result.result.content)
        cost = _record(
            request, caller, req, started,
            dep=result.deployment, usage=usage, attempts=result.attempts, fallback=result.fallback_used,
        )
        if not result.fallback_used:  # a backup's answer should not outlive the outage
            gw.cache.put(cache_key, CachedAnswer(result.deployment, result.result.content, usage, cost),
                         result.result.finish_reason)
        if plan:
            elapsed = int((time.perf_counter() - started) * 1000)
            gw.optimizer.observe(plan, req, result.deployment, result.result.content, cost, elapsed,
                                 _was_tried(plan, gw, result))
        message: dict[str, Any] = {"role": "assistant", "content": result.result.content}
        if result.result.tool_calls:
            message |= {"content": result.result.content or None, "tool_calls": result.result.tool_calls}
        body = {
            "id": request_id,
            "object": "chat.completion",
            "created": created,
            "model": result.deployment.name,
            "choices": [{
                "index": 0,
                "message": message,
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
                **({"skipped": result.skipped} if result.skipped else {}),
                **({"trace": result.trace} if want_trace else {}),
                **({"optimizer": plan.public()} if plan else {}),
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
        finish: str | None = None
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
                if c.tool_calls:
                    yield sse(chunk({"tool_calls": c.tool_calls}))
        except Exception as e:  # provider died mid-stream: we can no longer fall back
            error = f"Stream interrupted: {e}"
            yield sse(_error_body(error, "stream_error", 502))
        finally:
            full = "".join(text_parts)
            usage = fill_usage(req, usage, full)
            cost = _record(
                request, caller, req, started,
                dep=dep, usage=usage, attempts=route.attempts, fallback=route.fallback_used, error=error,
            )
        if error is None:  # never reached if the client disconnected, so half answers are not compared
            if not route.fallback_used:
                gw.cache.put(cache_key, CachedAnswer(dep, full, usage, cost), finish or "")
            if plan:
                gw.optimizer.observe(plan, req, dep, full, cost, int((time.perf_counter() - started) * 1000),
                                     _was_tried(plan, gw, route))
            yield sse(chunk({}, finish or "stop"))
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
                **({"skipped": route.skipped} if route.skipped else {}),
                **({"trace": route.trace} if want_trace else {}),
                **({"optimizer": plan.public()} if plan else {}),
            }
            yield sse(final)
        yield "data: [DONE]\n\n"

    headers = _gateway_headers(dep, None, route.fallback_used, len(route.attempts) + 1)
    headers["Cache-Control"] = "no-cache"
    return StreamingResponse(events(), media_type="text/event-stream", headers=headers)
