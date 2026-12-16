"""The interface every provider adapter implements, plus shared HTTP helpers."""

import json
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..config import Deployment
from ..schemas import ChatRequest, ChatResult, StreamChunk


class ProviderError(Exception):
    """A failed provider call. `retryable` decides whether the router retries it."""

    def __init__(self, message: str, status_code: int = 500, retryable: bool | None = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        if retryable is None:
            retryable = status_code in (408, 409, 429) or status_code >= 500
        self.retryable = retryable


class Provider(ABC):
    name: str = ""
    requires_api_key: bool = True

    @abstractmethod
    async def chat(self, client: httpx.AsyncClient, req: ChatRequest, dep: Deployment, timeout: float) -> ChatResult:
        ...

    @abstractmethod
    def stream(
        self, client: httpx.AsyncClient, req: ChatRequest, dep: Deployment, timeout: float
    ) -> AsyncIterator[StreamChunk]:
        ...

    def check_key(self, dep: Deployment) -> None:
        if self.requires_api_key and not dep.api_key:
            raise ProviderError(f"No API key configured for {dep.label}", status_code=401, retryable=False)


def _error_message(status: int, body: bytes) -> str:
    try:
        data = json.loads(body)
        err = data.get("error", data) if isinstance(data, dict) else data
        if isinstance(err, dict):
            return f"HTTP {status}: {err.get('message') or err}"
        if isinstance(err, list) and err and isinstance(err[0], dict):  # Gemini sometimes wraps in a list
            return f"HTTP {status}: {err[0].get('error', {}).get('message', err[0])}"
        return f"HTTP {status}: {err}"
    except (ValueError, AttributeError):
        return f"HTTP {status}: {body[:300].decode(errors='replace')}"


async def post_json(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
) -> dict[str, Any]:
    try:
        resp = await client.post(url, headers=headers, json=body, timeout=timeout)
    except httpx.TimeoutException as e:
        raise ProviderError(f"Timed out after {timeout}s", status_code=408) from e
    except httpx.HTTPError as e:
        raise ProviderError(f"Connection error: {e}", status_code=503) from e
    if resp.status_code >= 400:
        raise ProviderError(_error_message(resp.status_code, resp.content), status_code=resp.status_code)
    return resp.json()


async def stream_sse(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
) -> AsyncIterator[dict[str, Any]]:
    """POSTs and yields each `data:` JSON payload of a server-sent event stream."""
    try:
        async with client.stream("POST", url, headers=headers, json=body, timeout=timeout) as resp:
            if resp.status_code >= 400:
                raise ProviderError(_error_message(resp.status_code, await resp.aread()), resp.status_code)
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    yield json.loads(data)
                except ValueError:
                    continue
    except httpx.TimeoutException as e:
        raise ProviderError(f"Timed out after {timeout}s", status_code=408) from e
    except httpx.HTTPError as e:
        raise ProviderError(f"Connection error: {e}", status_code=503) from e
