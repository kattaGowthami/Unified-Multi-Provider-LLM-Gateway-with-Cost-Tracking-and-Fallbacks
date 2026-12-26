"""Loads config.yaml: the model list, fallback chains and router settings.

Example:

    models:
      - name: fast-chat            # the name clients send as "model"
        provider: groq             # which adapter to use
        model: llama-3.3-70b-versatile
        api_key: env:GROQ_API_KEY  # read from the environment
    fallbacks:
      fast-chat: [backup-chat]
    router:
      num_retries: 1
"""

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger(__name__)


def resolve_secret(value: Any) -> str | None:
    """`env:NAME` (or LiteLLM-style `os.environ/NAME`) reads an environment variable."""
    if value is None:
        return None
    value = str(value)
    for prefix in ("env:", "os.environ/"):
        if value.startswith(prefix):
            return os.getenv(value[len(prefix):]) or None
    return value


@dataclass
class Deployment:
    """One concrete provider model that serves a public model name."""

    name: str
    provider: str
    model: str
    api_key: str | None = None
    api_base: str | None = None
    input_cost_per_1m: float | None = None
    output_cost_per_1m: float | None = None
    weight: int = 1
    timeout: float | None = None
    type: str = "chat"  # "chat" | "embedding"
    limits: dict[str, float] = field(default_factory=dict)  # rpm, rpd, tpm, concurrent: see limits.py
    options: dict[str, Any] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return f"{self.name}:{self.provider}/{self.model}"

    @property
    def label(self) -> str:
        return f"{self.provider}/{self.model}"


@dataclass
class RouterSettings:
    num_retries: int = 1          # extra tries on the same deployment for retryable errors
    timeout: float = 60.0         # seconds per provider call
    retry_backoff: float = 0.5    # seconds, doubled on each retry
    cooldown_seconds: float = 30  # skip a failing deployment for this long
    max_wait: float = 0           # if every model is at its limit, wait up to this long for a free place


@dataclass
class CacheSettings:
    enabled: bool = False
    ttl_seconds: float = 3600
    max_entries: int = 1000


@dataclass
class Experiment:
    """Can `candidate` (cheap) replace `baseline` (premium)? See optimizer/engine.py."""

    name: str
    baseline: str
    candidate: str
    judge: str                    # model that compares answers when exact checks can't
    enabled: bool = True
    sample_rate: float = 0.1      # share of requests answered by both models
    min_pass_rate: float = 0.9    # the cheap answer must be at least as good this often
    confidence: float = 0.95
    look_every: int = 25          # comparisons between decisions
    max_samples: int = 500        # still unproven after this many: stop
    rollout: list[float] = field(default_factory=lambda: [0.05, 0.25, 1.0])
    auto_rollout: bool = False    # False: an admin approves each step up (rollback is always automatic)
    store_text: bool = False      # keep prompts and answers for human review
    retention_days: float = 7     # delete stored text after this

    def __post_init__(self) -> None:
        def check(ok: bool, message: str) -> None:
            if not ok:
                raise ValueError(f"experiment {self.name!r}: {message}")

        check(self.baseline != self.candidate, "baseline and candidate must differ")
        check(0 < self.sample_rate <= 1, "sample_rate must be above 0 and at most 1")
        check(0 < self.min_pass_rate < 1, "min_pass_rate must be between 0 and 1")
        check(0.5 <= self.confidence < 1, "confidence must be at least 0.5 and below 1")
        check(self.look_every >= 1 and self.max_samples >= self.look_every, "max_samples must be >= look_every >= 1")
        check(self.retention_days > 0, "retention_days must be above 0")
        steps = self.rollout
        check(bool(steps) and all(0 < s <= 1 for s in steps) and steps == sorted(set(steps)),
              "rollout must be increasing shares between 0 and 1")


@dataclass
class GatewayConfig:
    deployments: list[Deployment] = field(default_factory=list)
    fallbacks: dict[str, list[str]] = field(default_factory=dict)
    router: RouterSettings = field(default_factory=RouterSettings)
    experiments: list[Experiment] = field(default_factory=list)
    cache: CacheSettings = field(default_factory=CacheSettings)

    def model_names(self) -> list[str]:
        return list(dict.fromkeys(d.name for d in self.deployments))

    def deployments_for(self, name: str) -> list[Deployment]:
        return [d for d in self.deployments if d.name == name]


_KNOWN_KEYS = {
    "name", "provider", "model", "api_key", "api_base",
    "input_cost_per_1m", "output_cost_per_1m", "weight", "timeout", "limits", "type",
}
_LIMITS = {"rpm", "rpd", "tpm", "concurrent"}


def parse_config(data: dict[str, Any]) -> GatewayConfig:
    deployments = []
    for i, item in enumerate(data.get("models") or []):
        missing = [k for k in ("name", "provider", "model") if not item.get(k)]
        if missing:
            raise ValueError(f"models[{i}] is missing {', '.join(missing)}")
        limits = item.get("limits") or {}
        if set(limits) - _LIMITS or not all(isinstance(v, int | float) and v >= 1 for v in limits.values()):
            raise ValueError(f"models[{i}] limits: use {', '.join(sorted(_LIMITS))} with numbers of at least 1")
        deployments.append(
            Deployment(
                name=str(item["name"]),
                provider=str(item["provider"]).lower(),
                model=str(item["model"]),
                api_key=resolve_secret(item.get("api_key")),
                api_base=item.get("api_base"),
                input_cost_per_1m=item.get("input_cost_per_1m"),
                output_cost_per_1m=item.get("output_cost_per_1m"),
                weight=int(item.get("weight", 1)),
                timeout=item.get("timeout"),
                limits=limits,
                type=str(item.get("type", "chat")),
                options={k: v for k, v in item.items() if k not in _KNOWN_KEYS},
            )
        )

    fallbacks = {str(k): [str(m) for m in (v or [])] for k, v in (data.get("fallbacks") or {}).items()}
    router = RouterSettings(**(data.get("router") or {}))

    names = {d.name for d in deployments}
    _check_embeddings(deployments, fallbacks)
    for model, chain in fallbacks.items():
        for target in [model, *chain]:
            if target not in names:
                log.warning("fallbacks mention unknown model %r", target)

    experiments = _parse_experiments(
        data.get("experiments") or [], {d.name for d in deployments if d.type == "chat"})
    return GatewayConfig(deployments=deployments, fallbacks=fallbacks, router=router, experiments=experiments,
                         cache=CacheSettings(**(data.get("cache") or {})))


def _check_embeddings(deployments: list[Deployment], fallbacks: dict[str, list[str]]) -> None:
    """Vectors from different models can't be compared, so an embedding model may only be backed up by itself."""
    embedding = {}
    for d in deployments:
        if d.type not in ("chat", "embedding"):
            raise ValueError(f"model {d.name!r}: type must be chat or embedding")
        if d.type == "embedding" and embedding.setdefault(d.name, d.model) != d.model:
            raise ValueError(f"model {d.name!r}: every deployment of an embedding model must use the same model")
    if mixed := [d.name for d in deployments if d.type == "chat" and d.name in embedding]:
        raise ValueError(f"model {mixed[0]!r} is both a chat and an embedding model")
    for model, chain in fallbacks.items():
        if bad := [m for m in [model, *chain] if m in embedding]:
            raise ValueError(f"fallbacks: {bad[0]!r} is an embedding model, and those can't fall back to another model")


def _parse_experiments(items: list[dict[str, Any]], names: set[str]) -> list[Experiment]:
    experiments = []
    for i, item in enumerate(items):
        try:
            exp = Experiment(**item)
        except TypeError as e:  # missing or misspelled setting
            raise ValueError(f"experiments[{i}]: {str(e).replace('Experiment.__init__() ', '')}") from e
        for role in ("baseline", "candidate", "judge"):
            if getattr(exp, role) not in names:
                raise ValueError(f"experiment {exp.name!r}: {role} {getattr(exp, role)!r} is not a chat model here")
        if exp.judge in (exp.baseline, exp.candidate):
            log.warning("experiment %r: the judge is also a contestant, so its verdicts may be biased", exp.name)
        experiments.append(exp)
    for what in ("name", "baseline"):
        values = [getattr(e, what) for e in experiments]
        if len(values) != len(set(values)):
            raise ValueError(f"experiments: each {what} may be used only once")
    return experiments


def load_config(path: Path) -> GatewayConfig:
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    with path.open() as f:
        return parse_config(yaml.safe_load(f) or {})
