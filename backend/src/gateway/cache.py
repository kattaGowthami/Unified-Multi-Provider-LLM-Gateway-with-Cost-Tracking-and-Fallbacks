"""An exact-match answer cache: the same request twice costs one call.

Answers live in memory only. Each API key has its own entries, so one team never
sees another team's answers.
"""

import hashlib
import json
import time
from collections import OrderedDict
from dataclasses import dataclass

from .config import CacheSettings, Deployment
from .schemas import ChatRequest, Usage


@dataclass
class CachedAnswer:
    deployment: Deployment
    content: str
    usage: Usage
    cost: float  # what the original answer cost, which is what a hit saves


class Cache:
    def __init__(self, settings: CacheSettings):
        self.settings = settings
        self._items: OrderedDict[str, tuple[float, CachedAnswer]] = OrderedDict()

    def key(self, req: ChatRequest, key_id: int | None) -> str | None:
        """None if this request must not be cached."""
        extra = req.model_extra or {}
        if not self.settings.enabled or extra.get("tools") or extra.get("functions"):
            return None
        data = req.model_dump(exclude={"stream", "stream_options", "user"}, exclude_none=True)
        return hashlib.sha256(json.dumps([key_id, data], sort_keys=True, default=str).encode()).hexdigest()

    def get(self, key: str | None) -> CachedAnswer | None:
        if key is None or key not in self._items:
            return None
        expires, answer = self._items[key]
        if expires < time.monotonic():
            del self._items[key]
            return None
        self._items.move_to_end(key)
        return answer

    def put(self, key: str | None, answer: CachedAnswer, finish_reason: str) -> None:
        if key is None or finish_reason != "stop" or not answer.content.strip():
            return  # cut-off and empty answers should be tried again
        self._items[key] = (time.monotonic() + self.settings.ttl_seconds, answer)
        self._items.move_to_end(key)
        while len(self._items) > self.settings.max_entries:
            self._items.popitem(last=False)

    def clear(self) -> None:
        self._items.clear()
