import json

from conftest import chat


def test_health_needs_no_auth(client):
    assert client.get("/api/health").json()["status"] == "ok"


def test_missing_and_wrong_key(client):
    assert chat(client, {}).status_code == 401
    r = chat(client, {"Authorization": "Bearer nope"})
    assert r.status_code == 401
    assert r.json()["error"]["type"] == "authentication_error"


def test_chat_success_logs_cost(client, admin):
    r = chat(client, admin)
    assert r.status_code == 200
    body = r.json()
    assert body["object"] == "chat.completion"
    assert "hello there" in body["choices"][0]["message"]["content"]
    usage = body["usage"]
    expected = usage["prompt_tokens"] * 1000 / 1e6 + usage["completion_tokens"] * 2000 / 1e6
    assert abs(body["gateway"]["cost"] - expected) < 1e-9
    assert r.headers["x-gateway-fallback"] == "false"

    logs = client.get("/api/logs", headers=admin).json()
    assert logs["total"] == 1
    assert logs["items"][0]["status"] == "success"

    stats = client.get("/api/stats", headers=admin).json()
    assert stats["totals"]["requests"] == 1
    assert stats["by_model"][0]["model"] == "good"


def test_fallback_after_retries(client, admin):
    r = chat(client, admin, model="broken")
    assert r.status_code == 200
    body = r.json()
    assert body["model"] == "good"
    assert body["gateway"]["fallback_used"] is True
    assert body["gateway"]["attempts"] == 3  # broken x2 (1 retry), then good
    log = client.get("/api/logs", headers=admin).json()["items"][0]
    assert log["model_requested"] == "broken" and log["model_used"] == "good"
    assert log["fallback_used"] is True


def test_missing_provider_key_falls_back_without_retry(client, admin):
    body = chat(client, admin, model="no-key").json()
    assert body["model"] == "good"
    assert body["gateway"]["attempts"] == 2


def test_all_failed_returns_error_and_logs(client, admin):
    r = chat(client, admin, model="bad-request")
    assert r.status_code == 400
    assert r.json()["error"]["type"] == "all_deployments_failed"
    log = client.get("/api/logs?status=error", headers=admin).json()
    assert log["total"] == 1


def test_per_request_fallbacks(client, admin):
    body = chat(client, admin, model="bad-request", fallbacks=["good"]).json()
    assert body["model"] == "good"


def test_unknown_model(client, admin):
    assert chat(client, admin, model="nope").status_code == 404


def test_streaming(client, admin):
    with client.stream(
        "POST", "/v1/chat/completions", headers=admin,
        json={"model": "broken", "stream": True, "messages": [{"role": "user", "content": "stream me"}]},
    ) as r:
        assert r.status_code == 200
        assert r.headers["x-gateway-fallback"] == "true"
        lines = [line[6:] for line in r.iter_lines() if line.startswith("data: ")]
    assert lines[-1] == "[DONE]"
    events = [json.loads(x) for x in lines[:-1]]
    text = "".join(e["choices"][0]["delta"].get("content", "") for e in events if e.get("choices"))
    assert "stream me" in text
    assert events[-1]["usage"]["total_tokens"] > 0
    assert events[-1]["gateway"]["cost"] > 0
    assert client.get("/api/logs", headers=admin).json()["items"][0]["stream"] is True


def test_virtual_key_budget_and_model_limits(client, admin):
    r = client.post("/api/keys", headers=admin, json={"name": "team-a", "max_budget": 0.000001, "models": ["good"]})
    assert r.status_code == 201
    key = r.json()["key"]
    assert key.startswith("sk-gw-")
    user = {"Authorization": f"Bearer {key}"}

    assert [m["id"] for m in client.get("/v1/models", headers=user).json()["data"]] == ["good"]
    assert chat(client, user, model="broken").status_code == 403
    assert client.get("/api/stats", headers=user).status_code == 403  # not an admin

    assert chat(client, user).status_code == 200        # spends more than the budget
    r = chat(client, user)
    assert r.status_code == 402
    assert r.json()["error"]["type"] == "budget_exceeded"

    keys = client.get("/api/keys", headers=admin).json()
    assert keys[0]["spend"] > 0
    assert "key_hash" not in keys[0]


def test_configured_fallbacks_respect_key_model_limits(client, admin):
    def user_with(models):
        created = client.post("/api/keys", headers=admin, json={"name": "limited", "models": models}).json()
        return {"Authorization": f"Bearer {created['key']}"}

    # config.yaml has broken -> good, but this key may not use "good"
    limited = user_with(["broken"])
    for stream in (False, True):
        r = chat(client, limited, model="broken", stream=stream)
        assert r.status_code == 502
        assert {a["deployment"] for a in r.json()["error"]["attempts"]} == {"mock/broken-1"}

    assert chat(client, user_with(["broken", "good"]), model="broken").json()["model"] == "good"


def test_revoked_key(client, admin):
    created = client.post("/api/keys", headers=admin, json={"name": "temp"}).json()
    user = {"Authorization": f"Bearer {created['key']}"}
    assert chat(client, user).status_code == 200
    assert client.delete(f"/api/keys/{created['id']}", headers=admin).status_code == 200
    assert chat(client, user).status_code == 401


def test_models_endpoint(client, admin):
    data = client.get("/api/models", headers=admin).json()
    by_name = {d["name"]: d for d in data["deployments"]}
    assert by_name["no-key"]["has_api_key"] is False
    assert by_name["good"]["input_cost_per_1m"] == 1000
    assert data["fallbacks"]["broken"] == ["good"]


def test_simulated_outage_and_trace(client, admin):
    trace = {**admin, "x-gateway-trace": "on"}

    def steps(r):
        body = r.json()
        return [(s["model"], s["outcome"]) for s in (body.get("gateway") or body["error"])["trace"]]

    def outage(down):
        return client.put("/api/models/good/outage", headers=admin, json={"down": down}).status_code

    assert steps(chat(client, trace)) == [("good", "answered")]
    assert "trace" not in chat(client, admin).json()["gateway"]
    assert outage(True) == 200
    r = chat(client, trace)
    assert r.status_code == 502 and steps(r) == [("good", "failed")] * 2
    assert steps(chat(client, trace))[0] == ("good", "resting")
    outage(False)
    assert steps(chat(client, trace)) == [("good", "answered")]  # back at once
    assert client.put("/api/models/nope/outage", headers=admin, json={"down": True}).status_code == 404
