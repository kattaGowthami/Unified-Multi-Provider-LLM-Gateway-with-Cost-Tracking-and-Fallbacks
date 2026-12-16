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


@dataclass
class GatewayConfig:
    deployments: list[Deployment] = field(default_factory=list)
    fallbacks: dict[str, list[str]] = field(default_factory=dict)
    router: RouterSettings = field(default_factory=RouterSettings)

    def model_names(self) -> list[str]:
        return list(dict.fromkeys(d.name for d in self.deployments))

    def deployments_for(self, name: str) -> list[Deployment]:
        return [d for d in self.deployments if d.name == name]


_KNOWN_KEYS = {
    "name", "provider", "model", "api_key", "api_base",
    "input_cost_per_1m", "output_cost_per_1m", "weight", "timeout",
}


def parse_config(data: dict[str, Any]) -> GatewayConfig:
    deployments = []
    for i, item in enumerate(data.get("models") or []):
        missing = [k for k in ("name", "provider", "model") if not item.get(k)]
        if missing:
            raise ValueError(f"models[{i}] is missing {', '.join(missing)}")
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
                options={k: v for k, v in item.items() if k not in _KNOWN_KEYS},
            )
        )

    fallbacks = {str(k): [str(m) for m in (v or [])] for k, v in (data.get("fallbacks") or {}).items()}
    router = RouterSettings(**(data.get("router") or {}))

    names = {d.name for d in deployments}
    for model, chain in fallbacks.items():
        for target in [model, *chain]:
            if target not in names:
                log.warning("fallbacks mention unknown model %r", target)

    return GatewayConfig(deployments=deployments, fallbacks=fallbacks, router=router)


def load_config(path: Path) -> GatewayConfig:
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    with path.open() as f:
        return parse_config(yaml.safe_load(f) or {})
