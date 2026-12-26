"""Request/response types. The gateway speaks the OpenAI chat format."""

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="allow")

    role: str
    content: str | list[Any] | None = None
    name: str | None = None


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str
    messages: list[ChatMessage]
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    stop: str | list[str] | None = None
    stream: bool = False
    user: str | None = None
    # Gateway extension: extra fallback models for this request only.
    fallbacks: list[str] | None = None


def message_text(content: str | list[Any] | None) -> str:
    """Flattens OpenAI content (a string or a list of parts) into plain text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts = []
    for part in content:
        if isinstance(part, dict) and part.get("type") == "text":
            parts.append(str(part.get("text", "")))
        elif isinstance(part, str):
            parts.append(part)
    return "\n".join(parts)


def estimate_tokens(text: str) -> int:
    """Rough fallback when a provider does not report usage (~4 chars per token)."""
    return max(1, len(text) // 4) if text else 0


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


def fill_usage(req: "ChatRequest", usage: Usage | None, text: str) -> Usage:
    """Estimates token counts if the provider did not report them."""
    usage = usage or Usage()
    if not usage.prompt_tokens:
        usage.prompt_tokens = estimate_tokens("\n".join(message_text(m.content) for m in req.messages))
    if not usage.completion_tokens:
        usage.completion_tokens = estimate_tokens(text)
    return usage


@dataclass
class ChatResult:
    """What every provider adapter returns for a non-streaming call."""

    content: str
    finish_reason: str = "stop"
    usage: Usage = field(default_factory=Usage)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)  # OpenAI format


@dataclass
class StreamChunk:
    """One piece of a streaming response. `usage` usually arrives on the last one."""

    text: str = ""
    finish_reason: str | None = None
    usage: Usage | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)  # OpenAI streaming format, with "index"


class EmbeddingRequest(BaseModel):
    model: str
    input: str | list[str]
    dimensions: int | None = None
    encoding_format: Literal["float", "base64"] = "float"
    user: str | None = None

    @property
    def texts(self) -> list[str]:
        return [self.input] if isinstance(self.input, str) else self.input

    @property
    def stream(self) -> bool:
        return False


@dataclass
class EmbeddingResult:
    vectors: list[list[float]]
    usage: Usage = field(default_factory=Usage)
