import time

import httpx
import pytest
import yaml
from conftest import MASTER, chat
from fastapi.testclient import TestClient

from gateway import limits as limits_module
from gateway.config import Deployment, parse_config
from gateway.database import Database
from gateway.limits import Limits
from gateway.main import create_app
from gateway.providers.base import parse_retry_after
from gateway.router import AllDeploymentsFailedError, Router
from gateway.schemas import ChatRequest

ADMIN = {"Authorization": f"Bearer {MASTER}"}


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 1_000_000.0

        def time(self):
            return self.now

    c = Clock()
    monkeypatch.setattr(limits_module, "time", c)
    return c


def dep(**limits):
    return Deployment("a", "mock", "m", limits=limits)


def req(model="a", **kw):
    return ChatRequest(model=model, messages=[{"role": "user", "content": "hi"}], **kw)


# ---- counting --------------------------------------------------------------

def test_requests_per_minute_and_day(clock):
    lim, d = Limits(), dep(rpm=2, rpd=3)
    lim.start(d)
    clock.now += 20
    lim.start(d)
    assert lim.check(d).wait == pytest.approx(40)  # when the first call is a minute old
    clock.now += 41
    assert lim.check(d) is None
    lim.start(d)
    clock.now += 120
    refusal = lim.check(d)
    assert "daily" in refusal.reason and refusal.wait == pytest.approx(86400 - 181)


def test_tokens_per_minute(clock):
    lim, d = Limits(), dep(tpm=1000)
    assert lim.check(d, 5000) is None  # impossible to fit: let the provider decide
    lim.finish(d, lim.start(d, 100), tokens=900)  # real usage replaces the estimate
    assert lim.check(d, 50) is None
    assert lim.check(d, 200).wait == pytest.approx(60)


def test_background_calls_leave_half_for_users(clock):
    lim, d = Limits(), dep(rpm=4)
    lim.start(d)
    lim.start(d)
    assert lim.check(d, background=True) is not None
    assert lim.check(d) is None


def test_names_with_the_same_key_share_a_quota(clock):
    lim = Limits()
    one, two = (Deployment(n, "groq", "m", api_key="k", limits={"rpm": 1}) for n in "ab")
    lim.start(one)
    assert lim.check(two) is not None
    assert lim.check(Deployment("c", "groq", "m", api_key="other", limits={"rpm": 1})) is None


def test_daily_count_survives_a_restart(tmp_path):
    db, d = Database(tmp_path / "x.db"), dep(rpd=1)
    Limits(db).start(d)
    assert Limits(db).check(d) is not None


@pytest.mark.parametrize(("headers", "body", "expected"), [
    ({"retry-after": "7"}, b"", 7),
    ({}, b"Limit 10, Used 10. Please try again in 6s. Need more", 6),
    ({}, b"Please try again in 14m24s.", 864),
    ({}, b"Please try again in 1h2m3.5s.", 3723.5),
    ({}, b"Please try again in 690ms.", 0.69),
    ({}, b'{"details": [{"retryDelay": "38s"}]}', 38),
    ({}, b"Please retry in 18.5s.", 18.5),
    ({}, b"Too many requests", None),
])
def test_retry_after_is_understood(headers, body, expected):
    assert parse_retry_after(headers, body) == (pytest.approx(expected) if expected else None)


# ---- routing ------------------------------------------------------------------

def make_router(models, handler=None, **router):
    config = parse_config({"models": models, "fallbacks": {"a": ["b"]} if len(models) > 1 else {},
                           "router": {"retry_backoff": 0, **router}})
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler)) if handler else None
    return Router(config, client)


async def test_moves_on_at_the_limit_without_a_failed_call():
    r = make_router([{"name": "a", "provider": "mock", "model": "m1", "limits": {"rpm": 1}},
                     {"name": "b", "provider": "mock", "model": "m2"}])
    assert (await r.complete(req())).deployment.name == "a"
    second = await r.complete(req())
    assert second.deployment.name == "b" and second.fallback_used
    assert second.attempts == [] and second.skipped == ["mock/m1"]


async def test_provider_429_is_not_repeated_until_it_says_so():
    calls = []

    def handler(request):
        calls.append(request.url.host)
        if request.url.host == "one":
            return httpx.Response(429, text="Please try again in 5m0s.")
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    base = {"provider": "openai_compatible", "model": "m"}
    r = make_router([{**base, "name": "a", "api_base": "http://one"}, {**base, "name": "b", "api_base": "http://two"}],
                    handler, num_retries=2)
    for _ in range(3):
        assert (await r.complete(req())).deployment.name == "b"
    assert calls == ["one", "two", "two", "two"]


async def test_waits_for_a_place_only_up_to_max_wait():
    model = {"name": "a", "provider": "mock", "model": "m"}
    r = make_router([model], max_wait=2)
    r.limits.block(r.config.deployments[0], 0.2)
    started = time.monotonic()
    assert (await r.complete(req())).deployment.name == "a"
    assert 0.2 <= time.monotonic() - started < 1

    r.limits.block(r.config.deployments[0], 60)
    with pytest.raises(AllDeploymentsFailedError) as e:
        await r.complete(req())
    assert e.value.status_code == 429 and e.value.retry_after == pytest.approx(60, abs=1)


async def test_stream_holds_its_slot_until_it_ends():
    r = make_router([{"name": "a", "provider": "mock", "model": "m", "limits": {"concurrent": 1}}])
    d = r.config.deployments[0]
    route = await r.stream(req())
    assert r.limits.check(d) is not None
    async for _ in route.chunks:
        pass
    assert r.limits.check(d) is None


def test_bad_limits_are_rejected():
    for bad in ({"rmp": 5}, {"rpm": 0}, {"rpm": "ten"}):
        with pytest.raises(ValueError):
            parse_config({"models": [{"name": "a", "provider": "mock", "model": "m", "limits": bad}]})


# ---- through the API ---------------------------------------------------------------

@pytest.fixture
def make(settings):
    clients = []

    def _make(**config):
        price = {"input_cost_per_1m": 1000, "output_cost_per_1m": 1000}
        settings.config_path.write_text(yaml.safe_dump({"models": [
            {"name": "good", "provider": "mock", "model": "m1", **price},
            {"name": "limited", "provider": "mock", "model": "m2", "limits": {"rpm": 1}, **price},
            {"name": "broken", "provider": "mock", "model": "m3", "fail_rate": 1},
            {"name": "free", "provider": "mock", "model": "m4"},
            {"name": "judge", "provider": "mock", "model": "m5", "judge": True},
        ], "fallbacks": {"broken": ["good"]}, "router": {"num_retries": 0}, **config}))
        c = TestClient(create_app(settings))
        c.__enter__()
        clients.append(c)
        return c

    yield _make
    for c in clients:
        c.__exit__(None, None, None)


def test_api_answers_429_with_retry_after_and_shows_quota(make):
    c = make()
    assert chat(c, ADMIN, model="limited").status_code == 200
    r = chat(c, ADMIN, model="limited")
    assert r.status_code == 429 and 0 < int(r.headers["retry-after"]) <= 60
    quota = {d["name"]: d["quota"] for d in c.get("/api/models", headers=ADMIN).json()["deployments"]}["limited"]
    assert quota["used"]["rpm"] == 1 and quota["limits"] == {"rpm": 1}


def test_cache_answers_repeats_for_free(make):
    c = make(cache={"enabled": True})
    first, second = chat(c, ADMIN).json(), chat(c, ADMIN).json()
    assert first["gateway"]["cost"] > 0 and "cached" not in first["gateway"]
    assert second["gateway"] | {"cached": True, "cost": 0.0, "attempts": 0} == second["gateway"]
    assert second["choices"] == first["choices"]
    streamed = chat(c, ADMIN, stream=True)
    assert '"cached": true' in streamed.text and streamed.text.endswith("data: [DONE]\n\n")

    assert "cached" not in chat(c, ADMIN, temperature=0.5).json()["gateway"]  # a different request
    assert "cached" not in chat(c, ADMIN | {"x-gateway-cache": "off"}).json()["gateway"]
    key = c.post("/api/keys", headers=ADMIN, json={"name": "t"}).json()["key"]
    assert "cached" not in chat(c, {"Authorization": f"Bearer {key}"}).json()["gateway"]  # not shared between keys

    totals = c.get("/api/stats", headers=ADMIN).json()["totals"]
    assert totals["cached"] == 2 and totals["cache_saved"] == pytest.approx(2 * first["gateway"]["cost"])


def test_backup_answers_and_disabled_cache_are_not_cached(make):
    c = make(cache={"enabled": True})
    for _ in range(2):
        assert "cached" not in chat(c, ADMIN, model="broken").json()["gateway"]
    c = make()
    for _ in range(2):
        assert "cached" not in chat(c, ADMIN).json()["gateway"]


def experiment(candidate):
    return {"experiments": [{"name": "e", "baseline": "good", "candidate": candidate, "judge": "judge",
                             "sample_rate": 1.0, "rollout": [1.0]}]}


def ask(c, n):
    for i in range(n):
        chat(c, ADMIN, messages=[{"role": "user", "content": f"topic {i}"}])
        c.portal.call(c.app.state.gw.optimizer.drain)
    return c.get("/api/optimizer", headers=ADMIN).json()


def test_free_model_shows_its_full_saving(make):
    c = make(**experiment("free"))
    ask(c, 1)
    c.post("/api/optimizer/e/general/promote", headers=ADMIN)
    s = ask(c, 5)["experiments"][0]["segments"][0]
    assert s["served_by_candidate"] == 5
    per_answer = chat(c, ADMIN | {"x-gateway-optimize": "off"},
                      messages=[{"role": "user", "content": "topic 1"}]).json()["gateway"]["cost"]
    assert s["gross_saving"] == pytest.approx(5 * per_answer, rel=0.05)


def test_running_out_of_quota_is_not_a_quality_problem(make):
    c = make(**experiment("limited"))
    ask(c, 5)  # one shadow call fits, the others are dropped
    report = c.get("/api/optimizer", headers=ADMIN).json()
    assert report["totals"]["comparisons"] == 1 and report["totals"]["dropped"] == 4
    c.post("/api/optimizer/e/general/promote", headers=ADMIN)
    ask(c, 5)  # live: premium answers instead
    s = c.get("/api/optimizer", headers=ADMIN).json()["experiments"][0]["segments"][0]
    assert s["round"]["scored"] == 0 and s["status"] == "active"


def test_old_database_is_upgraded(tmp_path):
    db = Database(tmp_path / "old.db")
    db._execute("ALTER TABLE request_logs DROP COLUMN cached")
    db._execute("ALTER TABLE request_logs DROP COLUMN cache_saved")
    db.close()
    assert Database(tmp_path / "old.db").stats()["totals"]["cached"] == 0
