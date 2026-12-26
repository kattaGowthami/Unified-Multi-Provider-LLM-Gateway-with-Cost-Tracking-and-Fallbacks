import base64
import json
import struct

import httpx
import pytest
import yaml
from conftest import MASTER, chat
from fastapi.testclient import TestClient

from gateway.config import Deployment, parse_config
from gateway.main import create_app
from gateway.providers import ProviderError
from gateway.providers.anthropic import AnthropicProvider
from gateway.providers.gemini import GeminiProvider
from gateway.providers.openai_compat import OpenAICompatProvider
from gateway.schemas import ChatRequest, EmbeddingRequest

ADMIN = {"Authorization": f"Bearer {MASTER}"}
SCHEMA = {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}
TOOLS = [{"type": "function", "function": {"name": "weather", "description": "d", "parameters": SCHEMA}}]


def call(call_id, city, **extra):
    return {"id": call_id, "type": "function",
            "function": {"name": "weather", "arguments": json.dumps({"city": city})}, **extra}


def conversation(**kw):
    """Two parallel calls and their results."""
    return ChatRequest(model="a", tools=TOOLS, messages=[
        {"role": "user", "content": "weather?"},
        {"role": "assistant", "content": None, "tool_calls": [
            call("c1", "Pune", extra_content={"google": {"thought_signature": "sig"}}), call("c2", "Delhi")]},
        {"role": "tool", "tool_call_id": "c1", "content": "30"},
        {"role": "tool", "tool_call_id": "c2", "content": "20"},
    ], **kw)


async def run(provider, reply, request, stream=False, method="chat"):
    """(what was sent, the result)"""
    seen = {}

    def handler(r):
        seen.update(json.loads(r.content))
        if stream:
            return httpx.Response(200, text="".join(f"data: {json.dumps(e)}\n\n" for e in reply))
        return httpx.Response(200, json=reply)

    dep = Deployment("a", provider.name, "m", api_key="k")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        if stream:
            return seen, [c async for c in provider.stream(client, request, dep, 5)]
        return seen, await getattr(provider, method)(client, request, dep, 5)


# ---- tools ----------------------------------------------------------------

async def test_openai_tools():
    reply = {"choices": [{"message": {"content": None, "tool_calls": [call("x", "Pune")]},
                          "finish_reason": "tool_calls"}]}
    sent, result = await run(OpenAICompatProvider("groq"), reply, conversation())
    assert sent["tools"] == TOOLS and "extra_content" not in json.dumps(sent)
    assert result.tool_calls[0]["id"] == "x" and result.finish_reason == "tool_calls"


async def test_anthropic_tools():
    reply = {"content": [{"type": "tool_use", "id": "x", "name": "weather", "input": {"city": "Pune"}}],
             "stop_reason": "tool_use"}
    sent, result = await run(AnthropicProvider(), reply, conversation(tool_choice="required"))
    assert sent["tools"][0]["input_schema"] == SCHEMA and sent["tool_choice"] == {"type": "any"}
    assert [m["role"] for m in sent["messages"]] == ["user", "assistant", "user"]
    assert [b["tool_use_id"] for b in sent["messages"][2]["content"]] == ["c1", "c2"]
    assert sent["messages"][1]["content"][0]["input"] == {"city": "Pune"}
    assert json.loads(result.tool_calls[0]["function"]["arguments"]) == {"city": "Pune"}


async def test_anthropic_streams_tools():
    events = [
        {"type": "content_block_start", "content_block": {"type": "tool_use", "id": "x", "name": "weather"}},
        {"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": '{"city":'}},
        {"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": '"Pune"}'}},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 2}},
    ]
    _, chunks = await run(AnthropicProvider(), events, conversation(), stream=True)
    parts = [t for c in chunks for t in c.tool_calls]
    assert parts[0]["id"] == "x" and {p["index"] for p in parts} == {0}
    assert json.loads("".join(p["function"]["arguments"] for p in parts)) == {"city": "Pune"}
    assert chunks[-1].finish_reason == "tool_calls"


async def test_gemini_tools():
    part = {"functionCall": {"name": "weather", "args": {"city": "Pune"}}, "thoughtSignature": "new"}
    reply = {"candidates": [{"content": {"parts": [part]}, "finishReason": "STOP"}]}
    sent, result = await run(GeminiProvider(), reply, conversation(
        tool_choice={"type": "function", "function": {"name": "weather"}}))
    assert sent["tools"][0]["functionDeclarations"][0]["parametersJsonSchema"] == SCHEMA
    assert sent["toolConfig"]["functionCallingConfig"] == {"mode": "ANY", "allowedFunctionNames": ["weather"]}
    assert sent["contents"][1]["parts"][0]["thoughtSignature"] == "sig"  # given back to Gemini
    assert [p["functionResponse"]["name"] for p in sent["contents"][2]["parts"]] == ["weather", "weather"]
    assert result.finish_reason == "tool_calls"
    assert result.tool_calls[0]["extra_content"]["google"]["thought_signature"] == "new"
    _, chunks = await run(GeminiProvider(), [reply], conversation(), stream=True)
    assert chunks[0].tool_calls[0]["index"] == 0 and chunks[0].finish_reason == "tool_calls"


@pytest.mark.parametrize("provider", [AnthropicProvider(), GeminiProvider()])
async def test_images_are_refused_instead_of_silently_dropped(provider):
    image = {"type": "image_url", "image_url": {"url": "data:..."}}
    with pytest.raises(ProviderError):
        await run(provider, {}, ChatRequest(model="a", messages=[{"role": "user", "content": [image]}]))


# ---- embeddings ----------------------------------------------------------------

async def test_embedding_adapters():
    req = EmbeddingRequest(model="a", input=["x", "y"], dimensions=2)
    reply = {"data": [{"index": 1, "embedding": [3, 4]}, {"index": 0, "embedding": [1, 2]}]}
    sent, result = await run(OpenAICompatProvider("ollama"), reply, req, method="embed")
    assert sent["input"] == ["x", "y"] and result.vectors == [[1, 2], [3, 4]]  # put back in order
    sent, result = await run(GeminiProvider(), {"embeddings": [{"values": [1]}, {"values": [2]}]}, req, method="embed")
    assert sent["requests"][1]["outputDimensionality"] == 2 and result.vectors == [[1], [2]]


def test_embedding_models_cannot_be_mixed():
    def config(models, **extra):
        return parse_config({"models": [{"provider": "mock", "type": "embedding", **m} for m in models], **extra})

    config([{"name": "e", "model": "x"}, {"name": "e", "model": "x"}])
    with pytest.raises(ValueError, match="same model"):
        config([{"name": "e", "model": "x"}, {"name": "e", "model": "y"}])
    with pytest.raises(ValueError, match="fall back"):
        config([{"name": "e", "model": "x"}, {"name": "f", "model": "y"}], fallbacks={"e": ["f"]})


# ---- through the API ------------------------------------------------------------

@pytest.fixture
def client(settings):
    price = {"input_cost_per_1m": 1000, "output_cost_per_1m": 1000}
    settings.config_path.write_text(yaml.safe_dump({"models": [
        {"name": "good", "provider": "mock", "model": "m", "call_tools": True, **price},
        {"name": "embed", "type": "embedding", "provider": "mock", "model": "e", **price},
    ]}))
    with TestClient(create_app(settings)) as c:
        yield c


def test_tool_calls_reach_the_client(client):
    choice = chat(client, ADMIN, tools=TOOLS).json()["choices"][0]
    assert choice["finish_reason"] == "tool_calls" and choice["message"]["content"] is None
    assert choice["message"]["tool_calls"][0]["function"]["name"] == "weather"
    streamed = chat(client, ADMIN, tools=TOOLS, stream=True).text
    assert '"tool_calls": [{"index": 0' in streamed and '"finish_reason": "tool_calls"' in streamed


def test_embeddings_endpoint(client):
    def embed(**body):
        return client.post("/v1/embeddings", headers=ADMIN, json={"model": "embed", **body})

    r = embed(input=["one", "two"]).json()
    assert [d["index"] for d in r["data"]] == [0, 1] and r["gateway"]["cost"] > 0
    packed = embed(input="one", encoding_format="base64").json()["data"][0]["embedding"]
    assert struct.unpack("<8f", base64.b64decode(packed)) == pytest.approx(r["data"][0]["embedding"])
    assert client.get("/api/logs", headers=ADMIN).json()["total"] == 2
    assert embed(input=[]).status_code == embed(input=[""]).status_code == 400
    assert client.post("/v1/embeddings", headers=ADMIN, json={"model": "good", "input": "x"}).status_code == 400
    assert chat(client, ADMIN, model="embed").status_code == 400


def test_key_rate_limits(client, settings):
    created = client.post("/api/keys", headers=ADMIN, json={"name": "team", "rpm": 2}).json()
    team = {"Authorization": f"Bearer {created['key']}"}
    assert [chat(client, team).status_code for _ in range(3)] == [200, 200, 429]
    r = chat(client, team)
    assert r.json()["error"]["type"] == "rate_limit_error" and 0 < int(r.headers["retry-after"]) <= 60
    assert chat(client, ADMIN).status_code == 200  # others are not affected

    url = f"/api/keys/{created['id']}/limits"
    assert client.put(url, headers=ADMIN, json={"rpd": 3}).json()["rpm"] is None
    assert [chat(client, team).status_code for _ in range(2)] == [200, 429]
    with TestClient(create_app(settings)) as restarted:
        assert chat(restarted, team).status_code == 429  # a restart doesn't reset the day
    assert client.put(url, headers=ADMIN, json={"rpm": 0}).status_code == 422


def test_auto_uses_the_default_model_of_the_key(client):
    def create(**body):
        return client.post("/api/keys", headers=ADMIN, json={"name": "team", **body})

    team = {"Authorization": f"Bearer {create(default_model='good').json()['key']}"}
    assert chat(client, team, model="auto").json()["model"] == "good"
    assert chat(client, ADMIN, model="auto").status_code == 400
    assert create(default_model="nope").status_code == 400
    assert create(default_model="good", models=["embed"]).status_code == 400
