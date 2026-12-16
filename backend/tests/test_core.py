import json

import httpx
import pytest

from gateway.config import Deployment, parse_config, resolve_secret
from gateway.pricing import compute_cost, get_price
from gateway.providers.anthropic import AnthropicProvider
from gateway.providers.gemini import GeminiProvider
from gateway.providers.openai_compat import OpenAICompatProvider
from gateway.router import AllDeploymentsFailedError, Router, UnknownModelError
from gateway.schemas import ChatRequest, Usage


def req(model="a", **kw):
    messages = [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]
    return ChatRequest(model=model, messages=messages, **kw)


# ---- config & pricing ---------------------------------------------------

def test_resolve_secret(monkeypatch):
    monkeypatch.setenv("MY_KEY", "abc")
    assert resolve_secret("env:MY_KEY") == "abc"
    assert resolve_secret("os.environ/MY_KEY") == "abc"
    assert resolve_secret("env:NOT_SET_ANYWHERE") is None
    assert resolve_secret("literal") == "literal"


def test_parse_config_rejects_incomplete_models():
    with pytest.raises(ValueError):
        parse_config({"models": [{"name": "x", "provider": "mock"}]})


def test_pricing_lookup_and_override():
    assert get_price(Deployment("x", "openai", "gpt-4o-mini")) == (0.15, 0.60)
    assert get_price(Deployment("x", "openrouter", "openai/gpt-4o-mini")) == (0.15, 0.60)
    assert get_price(Deployment("x", "ollama", "llama3")) == (0.0, 0.0)
    assert get_price(Deployment("x", "openai", "unknown-model")) is None
    dep = Deployment("x", "openai", "gpt-4o-mini", input_cost_per_1m=10, output_cost_per_1m=20)
    assert compute_cost(dep, Usage(1_000_000, 500_000)) == 20.0


# ---- router ----------------------------------------------------------------

def make_router(models, fallbacks=None, retries=1):
    config = parse_config({
        "models": models,
        "fallbacks": fallbacks or {},
        "router": {"num_retries": retries, "retry_backoff": 0},
    })
    return Router(config)


async def test_router_load_balances_and_cools_down():
    router = make_router([
        # "bad" is weighted so heavily it is (practically) always tried first.
        {"name": "a", "provider": "mock", "model": "bad", "fail_rate": 1.0, "weight": 10**9},
        {"name": "a", "provider": "mock", "model": "ok"},
    ], retries=0)
    first = await router.complete(req())
    assert first.deployment.model == "ok" and len(first.attempts) == 1
    # "bad" is now cooling down, so the next request goes straight to "ok".
    for _ in range(5):
        result = await router.complete(req())
        assert result.deployment.model == "ok" and not result.attempts


async def test_router_all_failed():
    router = make_router([{"name": "a", "provider": "mock", "model": "bad", "fail_rate": 1.0}], retries=2)
    with pytest.raises(AllDeploymentsFailedError) as e:
        await router.complete(req())
    assert len(e.value.attempts) == 3


async def test_router_unknown_model():
    router = make_router([{"name": "a", "provider": "mock", "model": "ok"}])
    with pytest.raises(UnknownModelError):
        await router.complete(req("zzz"))


# ---- provider adapters (against a fake HTTP server) ------------------------

def fake_client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_openai_adapter():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "hey"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 2},
        })

    dep = Deployment("a", "groq", "llama-3.1-8b-instant", api_key="k")
    async with fake_client(handler) as client:
        result = await OpenAICompatProvider("groq").chat(client, req(), dep, 5)
    assert seen["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert seen["auth"] == "Bearer k"
    assert seen["body"]["model"] == "llama-3.1-8b-instant"
    assert result.content == "hey" and result.usage.completion_tokens == 2


async def test_anthropic_adapter_translates_format():
    seen = {}

    def handler(request: httpx.Request):
        seen["body"] = json.loads(request.content)
        seen["headers"] = request.headers
        return httpx.Response(200, json={
            "content": [{"type": "text", "text": "hello"}],
            "stop_reason": "max_tokens",
            "usage": {"input_tokens": 7, "output_tokens": 3},
        })

    dep = Deployment("a", "anthropic", "claude-sonnet-5-5", api_key="k")
    async with fake_client(handler) as client:
        result = await AnthropicProvider().chat(client, req(temperature=0.5), dep, 5)
    assert seen["body"]["system"] == "be brief"
    assert seen["body"]["messages"] == [{"role": "user", "content": "hi"}]
    assert "temperature" not in seen["body"]
    assert seen["headers"]["x-api-key"] == "k"
    assert result.finish_reason == "length"
    assert (result.usage.prompt_tokens, result.usage.completion_tokens) == (7, 3)


async def test_anthropic_streaming():
    events = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 4}}},
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hel"}},
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "lo"}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 2}},
    ]
    sse = "".join(f"event: x\ndata: {json.dumps(e)}\n\n" for e in events)

    def handler(_):
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    dep = Deployment("a", "anthropic", "claude-sonnet-5-5", api_key="k")
    async with fake_client(handler) as client:
        chunks = [c async for c in AnthropicProvider().stream(client, req(), dep, 5)]
    assert "".join(c.text for c in chunks) == "Hello"
    assert chunks[-1].usage == Usage(4, 2)


async def test_gemini_adapter():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": "yo"}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 1},
        })

    dep = Deployment("a", "gemini", "gemini-2.5-flash", api_key="k")
    async with fake_client(handler) as client:
        result = await GeminiProvider().chat(client, req(max_tokens=50), dep, 5)
    assert seen["url"].endswith("/models/gemini-2.5-flash:generateContent")
    assert seen["body"]["systemInstruction"]["parts"][0]["text"] == "be brief"
    assert seen["body"]["generationConfig"]["maxOutputTokens"] == 50
    assert result.content == "yo" and result.usage.prompt_tokens == 3


async def test_http_errors_become_provider_errors():
    from gateway.providers import ProviderError

    def handler(_):
        return httpx.Response(429, json={"error": {"message": "slow down"}})

    dep = Deployment("a", "openai", "gpt-4o-mini", api_key="k")
    async with fake_client(handler) as client:
        with pytest.raises(ProviderError) as e:
            await OpenAICompatProvider("openai").chat(client, req(), dep, 5)
    assert e.value.status_code == 429 and e.value.retryable
    assert "slow down" in e.value.message
