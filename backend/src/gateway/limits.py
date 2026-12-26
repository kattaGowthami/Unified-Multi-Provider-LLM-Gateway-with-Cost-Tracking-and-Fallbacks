"""Keeps each provider account inside its rate limits, so free tiers can be used safely.

Limits are set per model in config.yaml:

    limits: {rpm: 10, rpd: 100, tpm: 8000, concurrent: 1}

The router asks before each call. If a limit is reached it goes straight to the next
model, without wasting a call. When a provider still answers 429, the time it asks us
to wait is respected. Entries with the same provider, model and key share one quota.

Requests per day are counted over the last 24 hours. Providers that reset at a fixed
hour may allow a little more than this.
"""

import hashlib
import math
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime

from .config import Deployment
from .database import Database

MINUTE, DAY = 60.0, 86_400.0
BACKGROUND_SHARE = 0.5   # tests may use at most half of a quota; the rest is kept for users
SLOT_EXPIRY = 900.0      # a lost stream must not hold a slot forever

SCHEMA = """
CREATE TABLE IF NOT EXISTS quota_calls (quota TEXT NOT NULL, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_quota_calls ON quota_calls(at);
"""


@dataclass
class Call:
    at: float
    tokens: int


@dataclass
class _Quota:
    calls: deque[Call] = field(default_factory=deque)      # last 24 h
    running: list[Call] = field(default_factory=list)
    blocked_until: float = 0.0                             # set by the provider's 429


@dataclass
class Refusal:
    reason: str
    wait: float  # seconds until it is worth trying again


class Limits:
    def __init__(self, db: Database | None = None):
        self.db = db
        self._quotas: dict[str, _Quota] = {}
        if db:  # daily counts survive a restart
            with db._lock:
                db._conn.executescript(SCHEMA)
                db._conn.commit()
            db._execute("DELETE FROM quota_calls WHERE at < ?", (time.time() - DAY,))
            for row in db._query("SELECT quota, at FROM quota_calls ORDER BY at"):
                self._quotas.setdefault(row["quota"], _Quota()).calls.append(Call(row["at"], 0))

    @staticmethod
    def _id(dep: Deployment) -> str:
        account = hashlib.sha256(f"{dep.api_key}|{dep.api_base}".encode()).hexdigest()[:12]
        return f"{dep.label}#{account}"

    def _quota(self, dep: Deployment, now: float) -> _Quota:
        q = self._quotas.setdefault(self._id(dep), _Quota())
        while q.calls and q.calls[0].at <= now - DAY:
            q.calls.popleft()
        q.running = [c for c in q.running if c.at > now - SLOT_EXPIRY]
        return q

    def check(self, dep: Deployment, tokens: int = 0, background: bool = False) -> Refusal | None:
        """None if a call may start now. `tokens` is an estimate of what it will use."""
        now = time.time()
        q = self._quota(dep, now)
        if q.blocked_until > now:
            return Refusal("the provider asked us to wait", q.blocked_until - now)

        def cap(name: str) -> float:
            value = dep.limits.get(name)
            if value is None:
                return math.inf
            return max(1, value * BACKGROUND_SHARE) if background and name != "concurrent" else value

        if len(q.running) >= cap("concurrent"):
            return Refusal("all slots are busy", 0.25)
        if len(q.calls) >= cap("rpd"):
            oldest = q.calls[len(q.calls) - math.floor(cap("rpd"))]
            return Refusal("daily request limit reached", oldest.at + DAY - now)

        recent = [c for c in q.calls if c.at > now - MINUTE]
        if len(recent) >= cap("rpm"):
            return Refusal("requests per minute limit reached",
                           recent[len(recent) - math.floor(cap("rpm"))].at + MINUTE - now)
        used = sum(c.tokens for c in recent)
        if recent and used + tokens > cap("tpm"):  # a single huge request is left to the provider to judge
            for c in recent:
                used -= c.tokens
                if used + tokens <= cap("tpm"):
                    break
            return Refusal("tokens per minute limit reached", c.at + MINUTE - now)
        return None

    def start(self, dep: Deployment, tokens: int = 0) -> Call:
        call = Call(time.time(), tokens)
        q = self._quota(dep, call.at)
        q.calls.append(call)
        q.running.append(call)
        if self.db and "rpd" in dep.limits:
            self.db._execute("INSERT INTO quota_calls (quota, at) VALUES (?,?)", (self._id(dep), call.at))
        return call

    def finish(self, dep: Deployment, call: Call, tokens: int | None = None) -> None:
        if tokens:
            call.tokens = tokens
        q = self._quota(dep, time.time())
        q.running = [c for c in q.running if c is not call]

    def block(self, dep: Deployment, seconds: float) -> None:
        now = time.time()
        q = self._quota(dep, now)
        q.blocked_until = max(q.blocked_until, now + seconds)

    def usage(self, dep: Deployment) -> dict:
        """For the dashboard."""
        now = time.time()
        q = self._quota(dep, now)
        recent = [c for c in q.calls if c.at > now - MINUTE]
        return {
            "limits": dep.limits,
            "used": {"rpm": len(recent), "rpd": len(q.calls), "tpm": sum(c.tokens for c in recent),
                     "concurrent": len(q.running)},
            "blocked_seconds": max(0, math.ceil(q.blocked_until - now)),
        }


class KeyLimits:
    """Requests per minute and per day for each virtual key, so one team can't use up everyone's quota."""

    def __init__(self, db: Database):
        self.db = db
        self._calls: dict[int, deque[float]] = {}

    def admit(self, key_id: int, rpm: int | None, rpd: int | None) -> Refusal | None:
        """Counts the request and returns None, or says why it must wait."""
        now = time.time()
        if key_id not in self._calls:  # after a restart, continue from the request log
            since = datetime.fromtimestamp(now - DAY, UTC).isoformat(timespec="seconds")
            times = self.db.recent_request_times(key_id, since)
            self._calls[key_id] = deque(datetime.fromisoformat(t).timestamp() for t in times)
        calls = self._calls[key_id]
        while calls and calls[0] <= now - DAY:
            calls.popleft()
        if rpd and len(calls) >= rpd:
            return Refusal(f"This key's limit of {rpd} requests per day is reached.", calls[-rpd] + DAY - now)
        if rpm and len(calls) >= rpm and calls[-rpm] > now - MINUTE:
            return Refusal(f"This key's limit of {rpm} requests per minute is reached.", calls[-rpm] + MINUTE - now)
        calls.append(now)
        return None
