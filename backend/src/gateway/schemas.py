"""Request/response types. The gateway speaks the OpenAI chat format."""

from dataclasses import dataclass, field
from typing import Any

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


@dataclass
class ChatResult:
    """What every provider adapter returns for a non-streaming call."""

    content: str
    finish_reason: str = "stop"
    usage: Usage = field(default_factory=Usage)


@dataclass
class StreamChunk:
    """One piece of a streaming response. `usage` usually arrives on the last one."""

    text: str = ""
    finish_reason: str | None = None
    usage: Usage | None = None
