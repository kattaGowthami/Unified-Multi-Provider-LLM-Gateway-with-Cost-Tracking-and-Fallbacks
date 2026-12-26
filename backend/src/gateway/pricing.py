"""Cost calculation.

Prices are USD per 1 million tokens: (input, output). They are a starting
point only - provider prices change, so set `input_cost_per_1m` and
`output_cost_per_1m` on a model in config.yaml to override them.
"""

from .config import Deployment
from .schemas import Usage

DEFAULT_PRICES: dict[str, tuple[float, float]] = {
    # OpenAI
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1-nano": (0.10, 0.40),
    "text-embedding-3-small": (0.02, 0),
    "text-embedding-3-large": (0.13, 0),
    # Anthropic
    "claude-fable-5-2": (8.00, 40.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-haiku-4-5": (1.00, 5.00),
    # Google
    "gemini-embedding-001": (0.15, 0),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.0-flash": (0.10, 0.40),
    # Groq
    "llama-3.3-70b-versatile": (0.59, 0.79),
    "llama-3.1-8b-instant": (0.05, 0.08),
    "openai/gpt-oss-120b": (0.15, 0.75),
    "openai/gpt-oss-20b": (0.10, 0.50),
}

FREE_PROVIDERS = {"mock", "ollama"}


def get_price(dep: Deployment) -> tuple[float, float] | None:
    """Returns (input, output) USD per 1M tokens, or None if unknown."""
    if dep.input_cost_per_1m is not None or dep.output_cost_per_1m is not None:
        return float(dep.input_cost_per_1m or 0), float(dep.output_cost_per_1m or 0)
    if dep.provider in FREE_PROVIDERS:
        return 0.0, 0.0
    if dep.model in DEFAULT_PRICES:
        return DEFAULT_PRICES[dep.model]
    # "openrouter: anthropic/claude-haiku-4-5" -> try "claude-haiku-4-5"
    short = dep.model.rsplit("/", 1)[-1]
    return DEFAULT_PRICES.get(short)


def compute_cost(dep: Deployment, usage: Usage) -> float:
    price = get_price(dep)
    if price is None:
        return 0.0
    input_price, output_price = price
    cost = usage.prompt_tokens * input_price / 1_000_000 + usage.completion_tokens * output_price / 1_000_000
    return round(cost, 8)
