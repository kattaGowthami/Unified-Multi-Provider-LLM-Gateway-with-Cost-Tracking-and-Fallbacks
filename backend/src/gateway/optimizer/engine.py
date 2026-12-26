"""The optimizer: shadow tests, gradual rollout and automatic rollback.

Every (experiment, task type) moves through stages on its own:

    0% (shadow only) -> 5% -> 25% -> 100%          e.g. rollout: [0.05, 0.25, 1.0]

On a sample of requests both models answer, whichever one the user saw, and the
two answers are compared. Within a stage:

    proven good enough      -> next stage (at the last stage: keep monitoring)
    proven not good enough  -> rolled back to 0%
    still unclear at max_samples -> also stopped: the cheap model must prove itself

Each stage starts counting from zero, so a decision never rests on old data.
"""

import asyncio
import contextlib
import hashlib
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..config import Deployment, Experiment
from ..database import Database
from ..pricing import compute_cost, get_price
from ..router import AllDeploymentsFailedError, Router
from ..schemas import ChatMessage, ChatRequest, fill_usage, message_text
from . import quality
from .stats import alpha_for_look, decide, lower_bound, upper_bound
from .store import Store

log = logging.getLogger(__name__)

MAX_PENDING = 200          # comparisons waiting or running; beyond this new ones are dropped
MAX_CONCURRENT = 4
MAX_SEGMENTS = 50          # labels come from clients, so their number is capped
MAX_UNSCORED_SHARE = 0.2   # too many unreadable verdicts: the data can't be trusted
JUDGE_MAX_TOKENS = 1024


@dataclass
class Assignment:
    """What was decided for one request, before it was sent."""

    experiment: Experiment
    fingerprint: str
    segment: str
    epoch: int
    share: float
    arm: str          # "baseline" | "candidate"
    sampled: bool
    chain: list[str]  # models to try, in order

    @property
    def model(self) -> str:
        return self.chain[0]

    def public(self) -> dict[str, Any]:
        return {"experiment": self.experiment.name, "task": self.segment, "arm": self.arm, "rollout": self.share}


class Optimizer:
    def __init__(self, router: Router, db: Database, on_stop: Callable[[], None] = lambda: None):
        self.on_stop = on_stop  # called when traffic goes back to premium
        self.router = router
        self.db = db
        self.store = Store(db)
        self.dropped = 0
        self._tasks: set[asyncio.Task] = set()
        self._slots = asyncio.Semaphore(MAX_CONCURRENT)
        self.reload()

    # ---- configuration ------------------------------------------------------

    @property
    def experiments(self) -> list[Experiment]:
        return self.router.config.experiments

    def _fingerprint(self, exp: Experiment) -> str:
        """Changes when the models behind the names or the quality bar change: old evidence is then void."""
        config = self.router.config
        parts = [
            f"{role}={d.provider}/{d.model}@{d.api_base}"
            for role in ("baseline", "candidate", "judge")
            for d in config.deployments_for(getattr(exp, role))
        ]
        parts += [str(exp.min_pass_rate), str(exp.confidence), str(exp.rollout)]
        return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]

    def reload(self) -> None:
        """Call after the config changes. Rollouts whose models or rules changed start again from 0%."""
        self._fingerprints = {e.name: self._fingerprint(e) for e in self.experiments}
        for exp in self.experiments:
            for role in ("baseline", "candidate", "judge"):
                for dep in self.router.config.deployments_for(getattr(exp, role)):
                    if get_price(dep) is None:
                        log.warning("experiment %r: no price for %s, so its cost counts as $0. Set "
                                    "input_cost_per_1m and output_cost_per_1m.", exp.name, dep.label)
            for row in self.store.segments(exp.name):
                if row["fingerprint"] != self._fingerprints[exp.name]:
                    self.store.move(exp.name, row["segment"], fingerprint=self._fingerprints[exp.name],
                                    stage=0, status="active", ready=0, reason=None)
                    self.store.add_event(exp.name, row["segment"], "reset", 0, 0,
                                         "Models or rules changed in config.yaml, so testing starts again.")
        self.purge()

    def purge(self) -> None:
        for exp in self.experiments:
            self.store.purge_text(exp.name, exp.retention_days)

    @staticmethod
    def _share(exp: Experiment, state: dict[str, Any]) -> float:
        stage = min(state["stage"], len(exp.rollout))
        return exp.rollout[stage - 1] if stage and state["status"] == "active" else 0.0

    # ---- before the request ------------------------------------------------------

    def assign(self, req: ChatRequest, can_use, key_id: int | None, label: str | None = None) -> Assignment | None:
        exp = next((e for e in self.experiments if e.baseline == req.model and e.enabled), None)
        if exp is None or not can_use(exp.candidate) or not quality.is_text_only(req):
            return None

        segment = quality.classify(req, label)
        state = self.store.segment(exp.name, segment)
        if state is None:
            if len(self.store.segments(exp.name)) >= MAX_SEGMENTS:
                segment = "other"
            self.store.add_segment(exp.name, segment, self._fingerprints[exp.name])
            state = self.store.segment(exp.name, segment)

        share = self._share(exp, state)
        use_candidate = self._bucket(exp, req, key_id) < share
        chain = self.router.plan(exp.baseline, req.fallbacks)
        if use_candidate:  # if the cheap model fails, the premium one is next in line
            chain = [exp.candidate, *(m for m in chain if m != exp.candidate)]
        return Assignment(
            experiment=exp, fingerprint=state["fingerprint"], segment=segment, epoch=state["epoch"], share=share,
            arm="candidate" if use_candidate else "baseline",
            sampled=state["status"] == "active" and random.random() < exp.sample_rate,
            chain=chain,
        )

    @staticmethod
    def _bucket(exp: Experiment, req: ChatRequest, key_id: int | None) -> float:
        """A stable number in [0, 1) per conversation, so its later turns stay on the same model."""
        opening = []
        for m in req.messages:
            opening.append(f"{m.role}:{message_text(m.content)}")
            if m.role == "user":
                break
        digest = hashlib.sha256("\x00".join([exp.name, str(key_id), *opening]).encode()).digest()
        return int.from_bytes(digest[:8], "big") / 2**64

    # ---- after the request ---------------------------------------------------------

    def observe(self, a: Assignment, req: ChatRequest, dep: Deployment, text: str, cost: float, ms: int,
                was_tried: bool = False) -> None:
        """Books the saving and, for sampled requests, starts a comparison in the background."""
        exp = a.experiment
        if a.arm == "candidate" and dep.name == exp.candidate:
            self.store.add_served(exp.name, a.segment, a.fingerprint, cost)
        if not a.sampled:
            return
        if dep.name != a.model:
            # The cheap model failed on a live request: that is a fail. Being at a limit or in cooldown is not.
            if a.arm == "candidate" and was_tried:
                self._record(a, quality.Score(quality.WORSE, "error", "the model failed and a fallback answered"))
            return  # premium itself fell back, so there is no premium answer to compare with
        if len(self._tasks) >= MAX_PENDING:
            self.dropped += 1
            return
        task = asyncio.create_task(self._compare(a, req, text, cost, ms))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _call(self, model: str, req: ChatRequest) -> tuple[str, float, int]:
        """One background call to exactly this model (no fallbacks), logged so its cost is visible."""
        started = time.perf_counter()
        fields = {"key_name": "optimizer", "model_requested": model}
        try:
            route = await self.router.complete(req, chain=[model], background=True)
        except AllDeploymentsFailedError as e:
            self.db.log_request(**fields, status="error", error=str(e), attempts=len(e.attempts),
                                latency_ms=int((time.perf_counter() - started) * 1000))
            raise
        ms = int((time.perf_counter() - started) * 1000)
        usage = fill_usage(req, route.result.usage, route.result.content)
        cost = compute_cost(route.deployment, usage)
        self.db.log_request(
            **fields, model_used=model, deployment=route.deployment.label, provider=route.deployment.provider,
            prompt_tokens=usage.prompt_tokens, completion_tokens=usage.completion_tokens, cost=cost,
            latency_ms=ms, status="success", attempts=len(route.attempts) + 1,
        )
        return route.result.content, cost, ms

    async def _compare(self, a: Assignment, req: ChatRequest, served: str, served_cost: float, served_ms: int) -> None:
        try:
            async with self._slots:
                await self._compare_inner(a, req, served, served_cost, served_ms)
        except asyncio.CancelledError:
            raise
        except Exception:  # a background comparison must never take the gateway down
            log.exception("Comparison failed for experiment %s", a.experiment.name)

    async def _compare_inner(self, a: Assignment, req: ChatRequest, served: str, served_cost: float, served_ms: int):
        exp = a.experiment
        other = exp.baseline if a.arm == "candidate" else exp.candidate
        shadow_req = ChatRequest(**{
            **req.model_dump(exclude_none=True, exclude={"stream", "stream_options", "fallbacks"}), "model": other,
        })
        try:
            shadow, shadow_cost, shadow_ms = await self._call(other, shadow_req)
        except AllDeploymentsFailedError as e:
            if e.status_code == 429:  # says nothing about quality
                self.dropped += 1
                return
            verdict = quality.WORSE if other == exp.candidate else quality.UNSCORED
            self._record(a, quality.Score(verdict, "error", str(e)[:500]))
            return

        judge_cost = 0.0

        async def ask_judge(prompt: str) -> str:
            nonlocal judge_cost
            judge_req = ChatRequest(
                model=exp.judge, messages=[ChatMessage(role="user", content=prompt)], max_tokens=JUDGE_MAX_TOKENS)
            text, cost, _ = await self._call(exp.judge, judge_req)
            judge_cost += cost
            return text

        mine = {"text": served, "cost": served_cost, "ms": served_ms}
        theirs = {"text": shadow, "cost": shadow_cost, "ms": shadow_ms}
        base, cand = (theirs, mine) if a.arm == "candidate" else (mine, theirs)
        try:
            result = await quality.score(req, base["text"], cand["text"], ask_judge)
        except AllDeploymentsFailedError as e:
            method = "limit" if e.status_code == 429 else "judge"  # "limit" is not counted, only its cost is
            result = quality.Score(quality.UNSCORED, method, "the judge model failed")

        texts = {}
        if exp.store_text:
            prompt = "\n\n".join(f"{m.role}: {message_text(m.content)}" for m in req.messages)
            texts = {"prompt": prompt, "baseline_text": base["text"], "candidate_text": cand["text"]}
        elif result.method == "judge" and result.verdict != quality.UNSCORED:
            result.reason = ""  # the judge's explanation can quote the conversation
        self._record(a, result, baseline_cost=base["cost"], candidate_cost=cand["cost"], shadow_cost=shadow_cost,
                     judge_cost=judge_cost, baseline_ms=base["ms"], candidate_ms=cand["ms"], **texts)

    # ---- decisions ----------------------------------------------------------------------

    def _record(self, a: Assignment, result: quality.Score, **fields: Any) -> None:
        """Saves a comparison and acts on it. Has no awaits, so two comparisons can't interleave here."""
        self.store.add_pair(
            experiment=a.experiment.name, segment=a.segment, fingerprint=a.fingerprint, epoch=a.epoch,
            served_by=a.arm, verdict=result.verdict, method=result.method, reason=result.reason, **fields)
        state = self.store.segment(a.experiment.name, a.segment)
        if state["epoch"] == a.epoch and state["status"] == "active":  # else: started before the last change
            self._evaluate(a.experiment, state, scored=result.verdict != quality.UNSCORED)

    def _evaluate(self, exp: Experiment, state: dict[str, Any], scored: bool) -> None:
        t = self.store.round_totals(exp.name, state["segment"], state["epoch"])
        n, passes = t["scored"], t["passes"]
        trusted = t["total"] - n <= MAX_UNSCORED_SHARE * t["total"]

        if scored and n % exp.look_every == 0:
            d = decide(passes, n, n // exp.look_every, exp.min_pass_rate, 1 - exp.confidence)
            evidence = (f"{passes}/{n} answers were at least as good "
                        f"(true rate between {d.lower:.1%} and {d.upper:.1%}, target {exp.min_pass_rate:.0%})")
            if d.action == "rollback":
                return self._stop(exp, state, "rolled_back", f"Quality too low: {evidence}.")
            if d.action == "promote" and trusted:
                if t["candidate_cost"] >= t["baseline_cost"]:
                    return self._stop(exp, state, "stopped", "Quality is fine, but the model is not cheaper.")
                return self._pass(exp, state, f"Quality proven: {evidence}.")

        if t["total"] >= exp.max_samples:
            why = "too many comparisons could not be scored" if not trusted else f"{passes}/{n} passed"
            self._stop(exp, state, "inconclusive", f"Not proven after {t['total']} comparisons ({why}).")

    def _pass(self, exp: Experiment, state: dict[str, Any], reason: str) -> None:
        if state["stage"] >= len(exp.rollout):  # fully rolled out: start a fresh monitoring round
            self.store.move(exp.name, state["segment"], reason=reason)
        elif exp.auto_rollout:
            self._advance(exp, state, reason)
        else:
            self.store.move(exp.name, state["segment"], ready=1, reason=reason)
            if not state["ready"]:
                share = self._share(exp, state)
                self.store.add_event(exp.name, state["segment"], "ready", share, share, reason)

    def _advance(self, exp: Experiment, state: dict[str, Any], reason: str) -> None:
        stage = state["stage"] + 1
        self.store.add_event(exp.name, state["segment"], "promoted", self._share(exp, state),
                             exp.rollout[stage - 1], reason)
        self.store.move(exp.name, state["segment"], stage=stage, ready=0, reason=reason)

    def _stop(self, exp: Experiment, state: dict[str, Any], status: str, reason: str) -> None:
        log.warning("%s/%s %s: %s", exp.name, state["segment"], status, reason)
        self.store.add_event(exp.name, state["segment"], status, self._share(exp, state), 0, reason)
        self.store.move(exp.name, state["segment"], stage=0, status=status, ready=0, reason=reason)
        self.on_stop()

    def manual(self, experiment: str, segment: str, action: str) -> dict[str, Any]:
        """Admin buttons: promote, rollback, restart. Raises LookupError / ValueError."""
        exp = next((e for e in self.experiments if e.name == experiment), None)
        state = self.store.segment(experiment, segment)
        if exp is None or state is None:
            raise LookupError("Unknown experiment or task type.")
        if action == "promote":
            if state["status"] != "active" or state["stage"] >= len(exp.rollout):
                raise ValueError("Only an active rollout below 100% can be promoted.")
            self._advance(exp, state, "Promoted by an admin.")
        elif action == "rollback":
            if state["status"] != "active":
                raise ValueError("This rollout is already stopped.")
            self._stop(exp, state, "rolled_back", "Rolled back by an admin.")
        elif action == "restart":
            if state["status"] == "active":
                raise ValueError("This rollout is still active.")
            self.store.add_event(experiment, segment, "restarted", 0, 0, "Restarted by an admin.")
            self.store.move(experiment, segment, stage=0, status="active", ready=0, reason=None)
        return self.store.segment(experiment, segment)

    # ---- reporting --------------------------------------------------------------------------

    def report(self) -> dict[str, Any]:
        experiments = []
        for exp in self.experiments:
            segments = [self._segment_report(exp, s) for s in self.store.segments(exp.name)]
            experiments.append({
                "name": exp.name, "baseline": exp.baseline, "candidate": exp.candidate, "judge": exp.judge,
                "enabled": exp.enabled, "sample_rate": exp.sample_rate, "min_pass_rate": exp.min_pass_rate,
                "confidence": exp.confidence, "rollout": exp.rollout, "auto_rollout": exp.auto_rollout,
                "max_samples": exp.max_samples, "store_text": exp.store_text, "segments": segments,
            })
        rows = [s for e in experiments for s in e["segments"]]
        gross, overhead = sum(s["gross_saving"] for s in rows), sum(s["overhead"] for s in rows)
        return {
            "totals": {
                "gross_saving": gross, "overhead": overhead, "net_saving": gross - overhead,
                "comparisons": sum(s["comparisons"] for s in rows),
                "served_by_candidate": sum(s["served_by_candidate"] for s in rows),
                "pending": len(self._tasks), "dropped": self.dropped,
            },
            "experiments": experiments,
            "events": self.store.events(),
            "judge": self.store.judge_agreement(),
        }

    def _segment_report(self, exp: Experiment, state: dict[str, Any]) -> dict[str, Any]:
        t = self.store.round_totals(exp.name, state["segment"], state["epoch"])
        life = self.store.lifetime(exp.name, state["segment"], state["fingerprint"])
        n, passes = t["scored"], t["passes"]
        alpha = alpha_for_look(1 - exp.confidence, max(1, n // exp.look_every))
        # What the cheap model's traffic would have cost on the premium one, using the
        # price ratio measured on requests that both models answered.
        ratio = life["baseline_cost"] / life["candidate_cost"] if life["candidate_cost"] else None
        if ratio:
            gross = life["served_cost"] * (ratio - 1)
        else:  # a free cheap model has no ratio, so use the premium model's average cost per answer
            gross = life["served_requests"] * life["baseline_avg"] - life["served_cost"]
        return {
            "task": state["segment"], "status": state["status"], "ready": bool(state["ready"]),
            "share": self._share(exp, state), "stage": state["stage"], "reason": state["reason"],
            "updated_at": state["updated_at"],
            "round": {
                "scored": n, "passes": passes, "unscored": t["total"] - n,
                "pass_rate": passes / n if n else None,
                "lower": lower_bound(passes, n, alpha) if n else None,
                "upper": upper_bound(passes, n, alpha) if n else None,
            },
            "comparisons": life["pairs"], "served_by_candidate": life["served_requests"],
            "cost_ratio": ratio, "gross_saving": gross, "overhead": life["overhead"],
            "net_saving": gross - life["overhead"],
            "baseline_ms": life["baseline_ms"], "candidate_ms": life["candidate_ms"],
        }

    # ---- lifecycle ------------------------------------------------------------------------------

    async def housekeeping(self) -> None:
        while True:
            await asyncio.sleep(3600)
            self.purge()

    async def drain(self) -> None:
        """Waits for running comparisons (used by tests and scripts)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
