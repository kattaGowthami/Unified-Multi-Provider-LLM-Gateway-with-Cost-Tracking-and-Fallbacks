"""Ways a provider can break, and what the user should still get."""

import json

import httpx
import pytest

from gateway.config import parse_config
from gateway.router import AllDeploymentsFailedError, Router
from gateway.schemas import ChatRequest

OK = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}


def req(**kw):
    return ChatRequest(model="a", messages=[{"role": "user", "content": "hi"}], **kw)


def make(broken, healthy=lambda r: httpx.Response(200, json=OK), **router):
    """Model a answers with `broken`, its fallback b with `healthy`. Returns the router and the hosts called."""
    calls = []

    def handler(request):
        calls.append(request.url.host)
        return (broken if request.url.host == "one" else healthy)(request)

    base = {"provider": "openai_compatible", "model": "m"}
    config = parse_config({
        "models": [{**base, "name": "a", "api_base": "http://one"}, {**base, "name": "b", "api_base": "http://two"}],
        "fallbacks": {"a": ["b"]}, "router": {"retry_backoff": 0, **router}})
    return Router(config, httpx.AsyncClient(transport=httpx.MockTransport(handler))), calls


def sse(*events):
    return httpx.Response(200, text="".join(f"data: {json.dumps(e)}\n\n" for e in events))


def delta(finish=None, **d):
    return {"choices": [{"delta": d, "finish_reason": finish}]}


def timeout(request):
    raise httpx.ReadTimeout("slow", request=request)


def disconnect(request):
    raise httpx.ConnectError("refused", request=request)


@pytest.mark.parametrize("broken", [
    lambda r: httpx.Response(503),
    lambda r: httpx.Response(401, json={"error": {"message": "bad key"}}),
    lambda r: httpx.Response(200, text="<html>maintenance</html>"),
    lambda r: httpx.Response(200, json=None),
    lambda r: httpx.Response(200, json={"error": {"message": "overloaded"}}),
    lambda r: httpx.Response(200, json={"choices": ["surprise"]}),
    lambda r: httpx.Response(200, json={"choices": [{"message": {"content": " "}, "finish_reason": "stop"}]}),
    timeout, disconnect,
])
async def test_every_kind_of_failure_falls_back_and_the_broken_model_is_left_alone(broken):
    router, calls = make(broken)
    first = await router.complete(req())
    assert first.deployment.name == "b" and first.result.content == "ok" and first.attempts
    tried = calls.count("one")
    if any(word in first.attempts[0].error for word in ("empty", "Unexpected response (")):
        return  # odd replies move on, but may be about this one request, so the model is not put aside
    assert (await router.complete(req())).fallback_used
    assert calls.count("one") == tried


async def test_a_timeout_is_not_repeated_while_another_model_can_answer():
    router, calls = make(timeout, num_retries=3)
    await router.complete(req())
    assert calls == ["one", "two"]


async def test_a_model_in_cooldown_is_still_used_if_nothing_else_works():
    state = {"up": False}
    router, _ = make(lambda r: httpx.Response(200, json=OK) if state["up"] else httpx.Response(503),
                     lambda r: httpx.Response(503))
    with pytest.raises(AllDeploymentsFailedError):
        await router.complete(req())
    state["up"] = True
    assert (await router.complete(req())).deployment.name == "a"


async def test_cut_off_answers_are_kept():
    router, _ = make(lambda r: httpx.Response(200, json={
        "choices": [{"message": {"content": ""}, "finish_reason": "length"}]}))
    assert (await router.complete(req(max_tokens=1))).deployment.name == "a"


@pytest.mark.parametrize("events", [
    [delta(role="assistant", content=""), {"error": {"message": "overloaded"}}],  # breaks after an empty start
    [delta(role="assistant", content=""), delta("stop")],                         # ends without saying anything
    [],
])
async def test_streams_fall_back_until_real_text_arrives(events):
    router, _ = make(lambda r: sse(*events), lambda r: sse(delta(content="hel"), delta(content="lo"), delta("stop")))
    route = await router.stream(req())
    assert route.deployment.name == "b"
    assert "".join([c.text async for c in route.chunks]) == "hello"
