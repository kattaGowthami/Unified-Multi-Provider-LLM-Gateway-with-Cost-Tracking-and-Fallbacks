"""Provider registry: maps the `provider:` value in config.yaml to an adapter."""

from .anthropic import AnthropicProvider
from .base import Provider, ProviderError
from .gemini import GeminiProvider
from .mock import MockProvider
from .openai_compat import DEFAULT_BASES, OpenAICompatProvider

_PROVIDERS: dict[str, Provider] = {
    "anthropic": AnthropicProvider(),
    "gemini": GeminiProvider(),
    "mock": MockProvider(),
    "openai_compatible": OpenAICompatProvider("openai_compatible"),
    **{name: OpenAICompatProvider(name) for name in DEFAULT_BASES},
}

SUPPORTED_PROVIDERS = sorted(_PROVIDERS)


def get_provider(name: str) -> Provider:
    try:
        return _PROVIDERS[name]
    except KeyError:
        raise ProviderError(
            f"Unknown provider {name!r}. Supported: {', '.join(SUPPORTED_PROVIDERS)}",
            status_code=400,
            retryable=False,
        ) from None


__all__ = ["Provider", "ProviderError", "get_provider", "SUPPORTED_PROVIDERS"]
