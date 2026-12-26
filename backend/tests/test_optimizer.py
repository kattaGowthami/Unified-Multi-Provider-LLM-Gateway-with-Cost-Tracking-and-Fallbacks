import json
import random

import pytest
import yaml
from conftest import MASTER, chat
from fastapi.testclient import TestClient

from gateway.config import parse_config
from gateway.main import create_app
from gateway.optimizer import quality
from gateway.optimizer.stats import decide, lower_bound, upper_bound
from gateway.schemas import ChatRequest

ADMIN = {"Authorization": f"Bearer {MASTER}"}
MODELS = [
    {"name": "premium", "provider": "mock", "model": "premium-1", "input_cost_per_1m": 10, "output_cost_per_1m": 50},
    {"name": "cheap", "provider": "mock", "model": "cheap-1", "input_cost_per_1m": 1, "output_cost_per_1m": 5},
    {"name": "judge", "provider": "mock", "model": "judge-1", "judge": True},
]
EXPERIMENT = {"name": "save", "baseline": "premium", "candidate": "cheap", "judge": "judge", "sample_rate": 1.0,
              "look_every": 25, "max_samples": 100, "rollout": [0.5, 1.0], "auto_rollout": True}


@pytest.fixture
def make(settings):
    """make(experiment changes, cheap model changes) -> a running gateway."""
    clients = []

    def _make(experiment=None, cheap=None):
        write_config(settings, experiment, cheap)
        c = TestClient(create_app(settings))
        c.__enter__()
        clients.append(c)
        return c

    yield _make
    for c in clients:
        c.__exit__(None, None, None)


def write_config(settings, experiment=None, cheap=None):
    models = [m | (cheap or {}) if m["name"] == "cheap" else m for m in MODELS]
    settings.config_path.write_text(yaml.safe_dump({
        "models": models, "experiments": [EXPERIMENT | (experiment or {})],
        "router": {"num_retries": 0, "retry_backoff": 0, "cooldown_seconds": 0},
    }))


def send(c, n, headers=None, **extra):
    """n different conversations, waiting for each comparison."""
    out = []
    for _ in range(n):
        msg = [{"role": "user", "content": f"tell me about topic {random.random()}"}]
        out.append(chat(c, ADMIN | (headers or {}), model="premium", messages=msg, **extra))
        c.portal.call(c.app.state.gw.optimizer.drain)
    return out


def segment(c, i=0):
    return c.get("/api/optimizer", headers=ADMIN).json()["experiments"][0]["segments"][i]


# ---- statistics ------------------------------------------------------------

def test_bounds_match_known_values():
    # Exact cases: all n pass -> lower bound is alpha ** (1/n). 8/10 at 2.5% -> 0.4439 (published tables).
    assert lower_bound(50, 50, 0.05) == pytest.approx(0.05 ** (1 / 50), abs=1e-6)
    assert lower_bound(8, 10, 0.025) == pytest.approx(0.4439, abs=1e-4)
    assert upper_bound(8, 10, 0.025) == pytest.approx(0.9748, abs=1e-4)


def test_repeated_looks_keep_the_error_promise():
    """A model just below the target must be promoted in at most 5% of rounds, even with 20 looks each."""
    rng, wrong, rounds = random.Random(1), 0, 1000
    for _ in range(rounds):
        passes = 0
        for n in range(1, 501):
            passes += rng.random() < 0.899
            if n % 25 == 0:
                action = decide(passes, n, n // 25, 0.9, 0.05).action
                if action != "continue":
                    wrong += action == "promote"
                    break
    assert wrong / rounds <= 0.05


# ---- scoring ------------------------------------------------------------------

def ask(text="hi", **kw):
    return ChatRequest(model="m", messages=[{"role": "user", "content": text}], **kw)


def test_exact_checks():
    json_req = ask(response_format={"type": "json_object"})
    assert quality.exact_check(ask(), "Yes  it is", "yes it is")[0] == "tie"
    assert quality.exact_check(ask(), "yes", " ")[0] == "worse"
    assert quality.exact_check(json_req, '{"a": 1}', "sure! a is 1")[0] == "worse"
    assert quality.exact_check(json_req, '{"a":1,"b":2}', '{"b": 2, "a": 1}')[0] == "tie"
    assert quality.exact_check(ask(), "yes", "no") is None


@pytest.mark.parametrize(("replies", "expected"), [
    (["VERDICT: A", "VERDICT: B"], "worse"),       # premium won from both positions
    (["VERDICT: B", "VERDICT: A"], "better"),
    (["VERDICT: A", "VERDICT: A"], "tie"),         # always picks the first answer: position bias
    (["VERDICT: A", "VERDICT: TIE"], "worse"),
    (["VERDICT: A", "I can't decide"], "unscored"),
])
async def test_judge_runs_twice_with_answers_swapped(replies, expected):
    async def judge(_):
        return replies.pop(0)

    assert (await quality.score(ask(), "premium text", "cheap text", judge)).verdict == expected


def test_classify():
    assert quality.classify(ask("What is 12 * 7?")) == "math"
    assert quality.classify(ask("Summarize this email")) == "summarization"
    assert quality.classify(ask("hello")) == "general"
    assert quality.classify(ask("hello"), "Support Tickets!") == "support-tickets"


# ---- rollout ---------------------------------------------------------------------

def test_good_cheap_model_is_promoted_and_saves_money(make):
    c = make()
    first = send(c, 1)[0].json()
    assert first["model"] == "premium"  # nothing moves without evidence
    assert first["gateway"]["optimizer"]["arm"] == "baseline"
    send(c, 160)
    s = segment(c)
    assert s["share"] == 1.0 and s["status"] == "active"
    assert send(c, 1)[0].json()["model"] == "cheap"

    report = c.get("/api/optimizer", headers=ADMIN).json()
    s = report["experiments"][0]["segments"][0]
    assert [e["to_share"] for e in reversed(report["events"])] == [0.5, 1.0]
    assert s["cost_ratio"] == pytest.approx(10, rel=0.1)  # its prices are 10x lower
    assert s["gross_saving"] > 0 and s["overhead"] > 0
    assert report["totals"]["net_saving"] == pytest.approx(s["gross_saving"] - s["overhead"])


def test_bad_cheap_model_never_gets_traffic(make):
    c = make(cheap={"wrong_rate": 0.8})
    replies = send(c, 40)
    assert {r.json()["model"] for r in replies} == {"premium"}
    assert segment(c)["status"] == "rolled_back"
    before = segment(c)["comparisons"]
    send(c, 5)
    assert segment(c)["comparisons"] == before  # and we stop paying for tests


def test_quality_drop_after_rollout_rolls_back(make):
    c = make()
    send(c, 160)
    assert segment(c)["share"] == 1.0
    cheap = c.app.state.gw.config.deployments_for("cheap")[0]
    cheap.options["wrong_rate"] = 1.0
    send(c, 60)
    s = segment(c)
    assert s["status"] == "rolled_back" and s["share"] == 0
    assert send(c, 1)[0].json()["model"] == "premium"


def test_unclear_result_is_not_promoted(make):
    c = make({"min_pass_rate": 0.99, "max_samples": 30})
    send(c, 31)
    assert segment(c)["status"] == "inconclusive"


def test_task_types_roll_out_separately(make):
    c = make()
    send(c, 50, {"x-gateway-task": "easy"})
    cheap = c.app.state.gw.config.deployments_for("cheap")[0]
    cheap.options["wrong_rate"] = 1.0
    send(c, 25, {"x-gateway-task": "hard"})
    by_task = {s["task"]: s for s in c.get("/api/optimizer", headers=ADMIN).json()["experiments"][0]["segments"]}
    assert by_task["easy"]["share"] == 0.5
    assert by_task["hard"]["status"] == "rolled_back"


def test_cheap_model_that_is_not_cheaper_is_stopped(make):
    c = make(cheap={"input_cost_per_1m": 100, "output_cost_per_1m": 500})
    send(c, 50)
    assert segment(c)["status"] == "stopped"


def test_unreadable_judge_blocks_promotion(make):
    c = make({"max_samples": 20, "look_every": 10})
    c.app.state.gw.config.deployments_for("judge")[0].options.update(judge=False, reply="no idea")
    send(c, 21)
    s = segment(c)
    assert s["status"] == "inconclusive"


# ---- request path -----------------------------------------------------------------

def test_manual_approval_and_live_failure_falls_back_to_premium(make):
    c = make({"auto_rollout": False, "rollout": [1.0]})
    send(c, 50)
    s = segment(c)
    assert s["ready"] is True and s["share"] == 0
    url = "/api/optimizer/save/general"
    assert c.post(f"{url}/restart", headers=ADMIN).status_code == 409
    assert c.post(f"{url}/promote", headers=ADMIN).status_code == 200
    assert segment(c)["share"] == 1.0

    cheap = c.app.state.gw.config.deployments_for("cheap")[0]
    cheap.options["fail_rate"] = 1.0
    replies = send(c, 25)
    assert all(r.status_code == 200 and r.json()["model"] == "premium" for r in replies)  # users never notice
    assert segment(c)["status"] == "rolled_back"  # but every failure counted


def test_opt_out_tools_and_key_limits_skip_the_experiment(make):
    c = make()
    assert "optimizer" not in send(c, 1, {"x-gateway-optimize": "off"})[0].json()["gateway"]
    assert "optimizer" not in send(c, 1, tools=[{"type": "function"}])[0].json()["gateway"]
    key = c.post("/api/keys", headers=ADMIN, json={"name": "strict", "models": ["premium"]}).json()["key"]
    r = send(c, 1, {"Authorization": f"Bearer {key}"})[0]
    assert "optimizer" not in r.json()["gateway"]
    assert c.get("/api/optimizer", headers=ADMIN).json()["totals"]["comparisons"] == 0


def test_streams_are_compared_and_test_cost_is_not_charged_to_the_key(make):
    c = make()
    created = c.post("/api/keys", headers=ADMIN, json={"name": "team"}).json()
    r = send(c, 1, {"Authorization": f"Bearer {created['key']}"}, stream=True, stream_options={"include_usage": True})
    events = [json.loads(x[6:]) for x in r[0].text.splitlines() if x.startswith("data: {")]
    assert events[-1]["gateway"]["optimizer"]["arm"] == "baseline"
    assert segment(c)["comparisons"] == 1
    logs = c.get("/api/logs", headers=ADMIN).json()["items"]
    assert [x["key_name"] for x in logs].count("optimizer") >= 1  # test cost is visible...
    spend = c.get("/api/keys", headers=ADMIN).json()[0]["spend"]
    assert spend == pytest.approx(events[-1]["gateway"]["cost"])  # ...but the team pays only for its answer


def test_same_conversation_stays_on_one_model(make):
    c = make({"rollout": [0.5, 1.0], "sample_rate": 0.0001})
    send(c, 1)
    c.post("/api/optimizer/save/general/promote", headers=ADMIN)
    for i in range(10):
        messages = [{"role": "user", "content": f"start {i}"}]
        served = set()
        for turn in range(4):
            served.add(chat(c, ADMIN, model="premium", messages=messages).json()["model"])
            messages += [{"role": "assistant", "content": "ok"}, {"role": "user", "content": f"next {turn}"}]
        assert len(served) == 1


def test_swapping_the_model_voids_old_evidence(make, settings):
    c = make()
    send(c, 50)
    assert segment(c)["share"] == 0.5
    c.post("/api/config/reload", headers=ADMIN)
    assert segment(c)["share"] == 0.5  # nothing changed
    write_config(settings, cheap={"model": "cheap-2"})
    c.post("/api/config/reload", headers=ADMIN)
    assert segment(c)["share"] == 0 and segment(c)["comparisons"] == 0


# ---- privacy and human review ----------------------------------------------------------

def test_text_is_stored_only_when_enabled_and_can_be_reviewed(make, settings):
    c = make()
    send(c, 3)
    assert c.get("/api/optimizer/review", headers=ADMIN).json()["pair"] is None

    write_config(settings, {"store_text": True}, {"wrong_rate": 1.0})
    c.post("/api/config/reload", headers=ADMIN)
    send(c, 1)
    pair = c.get("/api/optimizer/review", headers=ADMIN).json()["pair"]
    assert set(pair) == {"id", "task", "prompt", "a", "b"}  # nothing reveals which model is which
    good = "b" if "[wrong]" in pair["a"] else "a"
    r = c.post(f"/api/optimizer/review/{pair['id']}", headers=ADMIN, json={"winner": good}).json()
    assert r["human"] == r["judge"] == "worse"
    assert c.get("/api/optimizer", headers=ADMIN).json()["judge"] == {
        "reviewed": 1, "agreed": 1, "human_fails": 1, "missed_fails": 0}

    store = c.app.state.gw.optimizer.store
    store.purge_text("save", days=-1)
    assert store.pair(pair["id"])["prompt"] is None


@pytest.mark.parametrize("change", [
    {"candidate": "nope"}, {"candidate": "premium"}, {"sample_rate": 0}, {"rollout": [0.5, 0.2]},
    {"min_pass_rate": 1.5}, {"typo": 1},
])
def test_bad_experiments_are_rejected(change):
    with pytest.raises(ValueError):
        parse_config({"models": MODELS, "experiments": [EXPERIMENT | change]})
