"""The interface every provider adapter implements, plus shared HTTP helpers."""

import json
import re
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Mapping
from typing import Any

import httpx

from ..config import Deployment
from ..schemas import ChatRequest, ChatResult, EmbeddingRequest, EmbeddingResult, StreamChunk


class ProviderError(Exception):
    """A failed provider call. `retryable` decides whether the router retries it."""

    def __init__(self, message: str, status_code: int = 500, retryable: bool | None = None,
                 retry_after: float | None = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        if retryable is None:
            retryable = status_code in (408, 409, 429) or status_code >= 500
        self.retryable = retryable
        self.retry_after = retry_after  # seconds, if the provider said how long to wait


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

    async def embed(
        self, client: httpx.AsyncClient, req: EmbeddingRequest, dep: Deployment, timeout: float
    ) -> EmbeddingResult:
        raise ProviderError(f"{self.name} has no embeddings in this gateway", status_code=400)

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


def parse_retry_after(headers: Mapping[str, str], body: bytes) -> float | None:
    """How long to wait after a 429: from the header, or from the message (Groq, OpenAI, Gemini)."""
    try:
        return max(0.0, float(headers.get("retry-after", "")))
    except ValueError:
        pass
    text = body.decode(errors="replace")
    if m := re.search(r'"retryDelay":\s*"([\d.]+)s"', text):
        return float(m[1])
    m = re.search(r"(?:try again|retry) in ((?:[\d.]+(?:ms|h|m|s))+)", text)
    if not m:
        return None
    seconds = {"h": 3600, "m": 60, "s": 1, "ms": 0.001}
    return sum(float(n) * seconds[unit] for n, unit in re.findall(r"([\d.]+)(ms|h|m|s)", m[1]))


def _http_error(status: int, headers: Mapping[str, str], body: bytes) -> ProviderError:
    wait = parse_retry_after(headers, body) if status == 429 else None
    return ProviderError(_error_message(status, body), status_code=status, retry_after=wait)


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
        raise _http_error(resp.status_code, resp.headers, resp.content)
    try:
        data = resp.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):  # e.g. a maintenance page with status 200
        raise ProviderError(f"The reply is not valid JSON: {resp.text[:200]}", status_code=502)
    return data


async def stream_sse(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
) -> AsyncIterator[dict[str, Any]]:
    """POSTs and yields each `data:` JSON payload of a server-sent event stream."""
    try:
        async with client.stream("POST", url, headers=headers, json=body, timeout=timeout) as resp:
            if resp.status_code >= 400:
                raise _http_error(resp.status_code, resp.headers, await resp.aread())
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    event = json.loads(data)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                if error := event.get("error"):  # errors can arrive inside a stream that started with 200
                    message = error.get("message") if isinstance(error, dict) else error
                    raise ProviderError(f"Error in stream: {message}", status_code=502)
                yield event
    except httpx.TimeoutException as e:
        raise ProviderError(f"Timed out after {timeout}s", status_code=408) from e
    except httpx.HTTPError as e:
        raise ProviderError(f"Connection error: {e}", status_code=503) from e
