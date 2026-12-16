"""Picks a deployment for each request, retries, and falls back.

For a request to model "A" with `fallbacks: {A: [B, C]}` the router tries:

  1. every deployment named A (weighted random order, healthy ones first),
     each up to `num_retries + 1` times for retryable errors (429, 5xx, timeouts)
  2. then the deployments of B, then C, the same way

A deployment that fails with a retryable error is put in "cooldown" for a
while, so the next requests try the others first.
"""

import asyncio
import logging
import random
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import httpx

from .config import Deployment, GatewayConfig
from .providers import ProviderError, get_provider
from .schemas import ChatRequest, ChatResult, StreamChunk

log = logging.getLogger(__name__)


@dataclass
class Attempt:
    deployment: str
    error: str
    status_code: int


@dataclass
class RouteResult:
    deployment: Deployment
    result: ChatResult
    attempts: list[Attempt] = field(default_factory=list)
    fallback_used: bool = False


@dataclass
class StreamRoute:
    deployment: Deployment
    chunks: AsyncIterator[StreamChunk]  # already started: its first chunk was received
    attempts: list[Attempt] = field(default_factory=list)
    fallback_used: bool = False


class UnknownModelError(Exception):
    pass


class AllDeploymentsFailedError(Exception):
    def __init__(self, model: str, attempts: list[Attempt]):
        self.model = model
        self.attempts = attempts
        last = attempts[-1] if attempts else None
        self.status_code = last.status_code if last else 503
        detail = f" Last error: {last.error}" if last else ""
        super().__init__(f"All deployments failed for model {model!r} after {len(attempts)} attempt(s).{detail}")


class Router:
    def __init__(self, config: GatewayConfig, client: httpx.AsyncClient | None = None):
        self.config = config
        self.client = client
        self._cooldown_until: dict[str, float] = {}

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

    def _candidates(self, req: ChatRequest):
        """Yields (deployment, is_fallback, try_number) in the order they should be tried."""
        for idx, name in enumerate(self.plan(req.model, req.fallbacks)):
            for dep in self._order(self.config.deployments_for(name)):
                for try_no in range(self.config.router.num_retries + 1):
                    yield dep, idx > 0, try_no

    def _timeout(self, dep: Deployment) -> float:
        return float(dep.timeout or self.config.router.timeout)

    async def _handle_failure(self, dep: Deployment, err: ProviderError, try_no: int, attempts: list[Attempt]) -> bool:
        """Records the failure. Returns True to retry the same deployment."""
        attempts.append(Attempt(dep.label, err.message, err.status_code))
        log.warning("%s failed (try %d): %s", dep.label, try_no + 1, err.message)
        if err.retryable:
            self._cool_down(dep)
            if try_no < self.config.router.num_retries:
                await asyncio.sleep(self.config.router.retry_backoff * (2**try_no))
                return True
        return False

    # ---- calls ------------------------------------------------------------

    async def complete(self, req: ChatRequest) -> RouteResult:
        attempts: list[Attempt] = []
        skip: str | None = None
        for dep, is_fallback, try_no in self._candidates(req):
            if dep.id == skip:
                continue
            try:
                provider = get_provider(dep.provider)
                result = await provider.chat(self.client, req, dep, self._timeout(dep))
                self._cooldown_until.pop(dep.id, None)
                return RouteResult(dep, result, attempts, fallback_used=is_fallback)
            except ProviderError as err:
                if not await self._handle_failure(dep, err, try_no, attempts):
                    skip = dep.id
        raise AllDeploymentsFailedError(req.model, attempts)

    async def stream(self, req: ChatRequest) -> StreamRoute:
        """Starts a stream. Falls back only if a deployment fails before its first chunk."""
        attempts: list[Attempt] = []
        skip: str | None = None
        for dep, is_fallback, try_no in self._candidates(req):
            if dep.id == skip:
                continue
            try:
                provider = get_provider(dep.provider)
                chunks = aiter(provider.stream(self.client, req, dep, self._timeout(dep)))
                first = await anext(chunks)
            except StopAsyncIteration:
                first, chunks = StreamChunk(finish_reason="stop"), _empty()
            except ProviderError as err:
                if not await self._handle_failure(dep, err, try_no, attempts):
                    skip = dep.id
                continue
            self._cooldown_until.pop(dep.id, None)
            return StreamRoute(dep, _prepend(first, chunks), attempts, fallback_used=is_fallback)
        raise AllDeploymentsFailedError(req.model, attempts)


async def _prepend(first: StreamChunk, rest: AsyncIterator[StreamChunk]) -> AsyncIterator[StreamChunk]:
    yield first
    async for chunk in rest:
        yield chunk


async def _empty() -> AsyncIterator[StreamChunk]:
    return
    yield  # unreachable: makes this function an async generator
