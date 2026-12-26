"""Helpers for translating OpenAI tool calls to and from other formats."""

import json
from typing import Any

from ..schemas import ChatMessage, ChatRequest
from .base import ProviderError


def functions(req: ChatRequest) -> list[dict[str, Any]]:
    """The function definitions in a request."""
    return [t["function"] for t in (req.model_extra or {}).get("tools") or [] if t.get("type") == "function"]


def tool_choice(req: ChatRequest) -> tuple[str, str | None]:
    """("auto" | "none" | "required", function name if one is forced)"""
    choice = (req.model_extra or {}).get("tool_choice") or "auto"
    if isinstance(choice, dict):
        return "required", (choice.get("function") or {}).get("name")
    return choice, None


def calls(message: ChatMessage) -> list[dict[str, Any]]:
    return (message.model_extra or {}).get("tool_calls") or []


def arguments(call: dict[str, Any]) -> dict[str, Any]:
    try:
        value = json.loads(call["function"].get("arguments") or "{}")
    except ValueError:
        value = None
    return value if isinstance(value, dict) else {}


def make_call(call_id: str, name: str, args: str) -> dict[str, Any]:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": args}}


def require_text(req: ChatRequest) -> None:
    """Images would be lost in translation. An error lets the router try a model that can see them."""
    for m in req.messages:
        if isinstance(m.content, list) and any(isinstance(p, dict) and p.get("type") != "text" for p in m.content):
            raise ProviderError("This adapter supports text only, not images or files", status_code=400)
