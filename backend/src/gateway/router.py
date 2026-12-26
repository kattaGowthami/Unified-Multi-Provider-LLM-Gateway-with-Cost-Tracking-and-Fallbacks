"""Picks a deployment for each request, retries, and falls back.

For a request to model "A" with `fallbacks: {A: [B, C]}` the router tries:

  1. every deployment named A (weighted random order, healthy ones first),
     each up to `num_retries + 1` times for retryable errors (429, 5xx, timeouts)
  2. then the deployments of B, then C, the same way

A broken deployment is put in "cooldown" for a while: the next requests try every
healthy model in the chain first, and come back to it only if those fail too.
Anything that isn't a usable answer counts as a failure: errors, timeouts, an
unreadable reply, an empty answer. A deployment that has reached
a rate limit (limits.py) is skipped without a call. If that leaves no model at
all, the request waits up to `max_wait` seconds for a place.
"""

import asyncio
import logging
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field

import httpx

from .config import Deployment, GatewayConfig
from .limits import Call, Limits, Refusal
from .providers import ProviderError, get_provider
from .schemas import (
    ChatRequest,
    ChatResult,
    EmbeddingRequest,
    EmbeddingResult,
    StreamChunk,
    estimate_tokens,
    message_text,
)

log = logging.getLogger(__name__)

BROKEN = {401, 403, 404}  # wrong key or retired model: retrying is useless, and so is asking first next time

Caller = Callable[[Deployment, Call], Awaitable]


@dataclass
class Attempt:
    deployment: str
    error: str
    status_code: int


@dataclass
class RouteResult:
    deployment: Deployment
    result: ChatResult | EmbeddingResult
    attempts: list[Attempt] = field(default_factory=list)
    fallback_used: bool = False
    skipped: list[str] = field(default_factory=list)  # models passed over because of a rate limit
    trace: list[dict] = field(default_factory=list)   # every step, for people: see Router._route


@dataclass
class StreamRoute:
    deployment: Deployment
    chunks: AsyncIterator[StreamChunk]  # already started: its first chunk was received
    attempts: list[Attempt] = field(default_factory=list)
    fallback_used: bool = False
    skipped: list[str] = field(default_factory=list)
    trace: list[dict] = field(default_factory=list)


class UnknownModelError(Exception):
    pass


class AllDeploymentsFailedError(Exception):
    def __init__(self, model: str, attempts: list[Attempt], skipped: dict[str, Refusal] | None = None,
                 trace: list[dict] | None = None):
        self.trace = trace or []
        self.model = model
        self.attempts = attempts
        self.retry_after = min((r.wait for r in skipped.values()), default=None) if skipped else None
        # A free place later means "try again", whatever else went wrong.
        self.status_code = 429 if skipped else attempts[-1].status_code if attempts else 503
        detail = f" Last error: {attempts[-1].error}" if attempts else ""
        if skipped:
            detail += " At their limit: " + "; ".join(f"{k} ({r.reason})" for k, r in skipped.items()) + "."
        super().__init__(f"All deployments failed for model {model!r} after {len(attempts)} attempt(s).{detail}")


class Router:
    def __init__(
        self, config: GatewayConfig, client: httpx.AsyncClient | None = None, limits: Limits | None = None
    ):
        self.config = config
        self.client = client
        self.limits = limits or Limits()
        self._cooldown_until: dict[str, float] = {}
        self.outages: set[str] = set()  # model names an admin switched off to test the fallbacks

    def simulate_outage(self, name: str, down: bool) -> None:
        """Makes every call to a model fail like a real outage, until it is switched back on (or a restart)."""
        (self.outages.add if down else self.outages.discard)(name)
        for dep in self.config.deployments_for(name):
            self._cooldown_until.pop(dep.id, None)

    # ---- planning -------------------------------------------------------

    def plan(self, model: str, extra_fallbacks: list[str] | None = None) -> list[str]:
        """Ordered list of model names to try."""
        if not self.config.deployments_for(model):
            raise UnknownModelError(f"Model {model!r} is not configured. Available: {self.config.model_names()}")
        chain = [model, *self.config.fallbacks.get(model, []), *(extra_fallbacks or [])]
        return [m for m in dict.fromkeys(chain) if self.config.deployments_for(m)]

    def is_cooling_down(self, dep: Deployment) -> bool:
        return self._cooldown_until.get(dep.id, 0) > time.monotonic()

    def _order(self, deps: list[Deployment]) -> list[Deployment]:
        """Weighted random order; deployments in cooldown go last."""
        remaining = list(deps)
        ordered: list[Deployment] = []
        while remaining:
            pick = random.choices(remaining, weights=[max(d.weight, 1) for d in remaining])[0]
            ordered.append(pick)
            remaining.remove(pick)
        return sorted(ordered, key=self.is_cooling_down)  # stable: keeps the random order within groups

    def _cool_down(self, dep: Deployment) -> None:
        self._cooldown_until[dep.id] = time.monotonic() + self.config.router.cooldown_seconds

    def _candidates(
        self, req: ChatRequest, can_use: Callable[[str], bool] | None, chain: list[str] | None
    ) -> list[tuple[Deployment, bool]]:
        """(deployment, is_fallback) in the order they should be tried.

        `chain` replaces the configured list of models. Models for which `can_use(name)` is false
        are skipped, so a key never falls back to a model it may not use.
        """
        found = [
            (dep, idx > 0)
            for idx, name in enumerate(chain or self.plan(req.model, req.fallbacks))
            if not can_use or can_use(name)
            for dep in self._order(self.config.deployments_for(name))
        ]
        return sorted(found, key=lambda item: self.is_cooling_down(item[0]))  # stable

    def _timeout(self, dep: Deployment) -> float:
        return float(dep.timeout or self.config.router.timeout)

    async def _try(self, dep: Deployment, tokens: int, background: bool, attempts: list[Attempt], call: Caller,
                   last: bool):
        """Calls one deployment, with retries. Returns its result, a Refusal (at its limit) or None (failed)."""
        for try_no in range(self.config.router.num_retries + 1):
            if refusal := self.limits.check(dep, tokens, background):
                return refusal
            slot = self.limits.start(dep, tokens)
            try:
                if dep.name in self.outages:
                    raise ProviderError("Simulated outage", status_code=503)
                result = await call(dep, slot)
            except BaseException as err:
                self.limits.finish(dep, slot)
                if not isinstance(err, Exception):  # cancelled: the client went away
                    raise
                if not isinstance(err, ProviderError):  # a reply the adapter could not read
                    err = ProviderError(f"Unexpected response ({type(err).__name__}: {err})", 502, retryable=False)
                attempts.append(Attempt(dep.label, err.message, err.status_code))
                log.warning("%s failed (try %d): %s", dep.label, try_no + 1, err.message)
                if err.retryable or err.status_code in BROKEN:
                    self._cool_down(dep)
                if err.retry_after is not None:
                    self.limits.block(dep, err.retry_after)
                    return self.limits.check(dep) or Refusal("the provider asked us to wait", 0.0)
                if not err.retryable or (err.status_code == 408 and not last):
                    return None  # after a timeout the user has waited enough: try another model
                if try_no < self.config.router.num_retries:
                    await asyncio.sleep(self.config.router.retry_backoff * (2**try_no))
                continue
            self._cooldown_until.pop(dep.id, None)
            return result
        return None

    async def _route(self, model: str, candidates: list[tuple[Deployment, bool]], tokens: int, background: bool,
                     call: Caller):
        """Returns (deployment, result, attempts, is_fallback, skipped, trace)."""
        attempts: list[Attempt] = []
        deadline = time.monotonic() + self.config.router.max_wait
        passed_over: dict[str, None] = {}
        trace: list[dict] = []

        def note(dep: Deployment, outcome: str, reason: str = "") -> None:
            trace.append({"model": dep.name, "deployment": dep.label, "outcome": outcome, "reason": reason})

        for dep, _ in candidates:
            if self.is_cooling_down(dep):
                note(dep, "resting", "It failed a moment ago, so it is only used if nothing else works.")
        while True:
            at_limit: dict[str, tuple[Deployment, bool, Refusal]] = {}
            for n, (dep, is_fallback) in enumerate(candidates, 1):
                before = len(attempts)
                result = await self._try(dep, tokens, background, attempts, call, last=n == len(candidates))
                for attempt in attempts[before:]:
                    note(dep, "failed", attempt.error)
                if isinstance(result, Refusal):
                    at_limit[dep.id] = (dep, is_fallback, result)
                    passed_over[dep.label] = None
                    note(dep, "at limit", result.reason)
                elif result is not None:
                    note(dep, "answered")
                    return dep, result, attempts, is_fallback, [x for x in passed_over if x != dep.label], trace
            wait = min((r.wait for *_, r in at_limit.values()), default=None)
            if wait is None or time.monotonic() + wait >= deadline:
                raise AllDeploymentsFailedError(
                    model, attempts, {dep.label: refusal for dep, _, refusal in at_limit.values()}, trace)
            await asyncio.sleep(wait + 0.05)
            candidates = [(dep, fb) for dep, fb, _ in at_limit.values()]  # the others really failed

    @staticmethod
    def _tokens(req: ChatRequest) -> int:
        return estimate_tokens("\n".join(message_text(m.content) for m in req.messages)) + (req.max_tokens or 0)

    # ---- calls ------------------------------------------------------------

    async def complete(
        self, req: ChatRequest, can_use: Callable[[str], bool] | None = None, chain: list[str] | None = None,
        background: bool = False,
    ) -> RouteResult:
        async def call(dep: Deployment, slot: Call) -> ChatResult:
            result = await get_provider(dep.provider).chat(self.client, req, dep, self._timeout(dep))
            self.limits.finish(dep, slot, result.usage.total_tokens)
            if _is_empty(result.content, result.tool_calls, result.finish_reason):
                raise ProviderError("The model gave an empty answer", status_code=502, retryable=False)
            return result

        dep, result, attempts, is_fallback, skipped, trace = await self._route(
            req.model, self._candidates(req, can_use, chain), self._tokens(req), background, call)
        return RouteResult(dep, result, attempts, is_fallback, skipped, trace)

    async def stream(
        self, req: ChatRequest, can_use: Callable[[str], bool] | None = None, chain: list[str] | None = None
    ) -> StreamRoute:
        """Starts a stream. Falls back if a deployment fails before it has sent any part of an answer."""
        async def call(dep: Deployment, slot: Call) -> AsyncIterator[StreamChunk]:
            chunks = aiter(get_provider(dep.provider).stream(self.client, req, dep, self._timeout(dep)))
            opening: list[StreamChunk] = []  # providers often start with chunks that hold no text yet
            async for chunk in chunks:
                opening.append(chunk)
                if chunk.text or chunk.tool_calls or chunk.finish_reason:
                    break
            end = opening[-1] if opening else StreamChunk()
            if _is_empty(end.text, end.tool_calls, end.finish_reason or "stop"):
                raise ProviderError("The model gave an empty answer", status_code=502, retryable=False)
            return self._tracked(dep, slot, _prepend(opening, chunks))

        dep, chunks, attempts, is_fallback, skipped, trace = await self._route(
            req.model, self._candidates(req, can_use, chain), self._tokens(req), False, call)
        return StreamRoute(dep, chunks, attempts, is_fallback, skipped, trace)

    async def embed(self, req: EmbeddingRequest) -> RouteResult:
        """Only deployments of the same model may answer: vectors of different models can't be mixed."""
        async def call(dep: Deployment, slot: Call) -> EmbeddingResult:
            result = await get_provider(dep.provider).embed(self.client, req, dep, self._timeout(dep))
            if len(result.vectors) != len(req.texts):
                raise ProviderError(f"Got {len(result.vectors)} vectors for {len(req.texts)} texts", status_code=502)
            self.limits.finish(dep, slot, result.usage.total_tokens)
            return result

        candidates = [(dep, False) for dep in self._order(self.config.deployments_for(req.model))]
        tokens = sum(estimate_tokens(t) for t in req.texts)
        dep, result, attempts, _, skipped, trace = await self._route(req.model, candidates, tokens, False, call)
        return RouteResult(dep, result, attempts, False, skipped, trace)

    async def _tracked(self, dep: Deployment, slot: Call, chunks: AsyncIterator[StreamChunk]):
        """Frees the slot and books the real token count when the stream ends."""
        tokens = None
        try:
            async for chunk in chunks:
                if chunk.usage:
                    tokens = chunk.usage.total_tokens
                yield chunk
        finally:
            self.limits.finish(dep, slot, tokens)


async def _prepend(opening: list[StreamChunk], rest: AsyncIterator[StreamChunk]) -> AsyncIterator[StreamChunk]:
    for chunk in opening:
        yield chunk
    async for chunk in rest:
        yield chunk


def _is_empty(text: str, tool_calls: list, finish_reason: str) -> bool:
    """An answer that ended normally but says nothing. Cut-off and filtered answers have their own finish reason."""
    return not text.strip() and not tool_calls and finish_reason in ("stop", "tool_calls")
