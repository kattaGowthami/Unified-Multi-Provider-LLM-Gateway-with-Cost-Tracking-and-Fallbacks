"""Sends a batch of requests to a running gateway so the dashboard has data.

    uv run python scripts/demo_traffic.py            # 30 requests
    uv run python scripts/demo_traffic.py 100 groq-chat mock-chat
"""

import os
import random
import sys

import httpx
from dotenv import load_dotenv

load_dotenv()

URL = os.getenv("GATEWAY_URL", "http://localhost:8000")
KEY = os.getenv("GATEWAY_MASTER_KEY", "sk-master-change-me")
PROMPTS = [
    "Explain what an LLM gateway does in one sentence.",
    "Give me three names for a coffee shop.",
    "What is 17 * 23?",
    "Write a haiku about fallbacks.",
]


def main() -> None:
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    models = sys.argv[2:] or ["mock-chat", "flaky-chat"]
    ok = failed = 0
    with httpx.Client(base_url=URL, headers={"Authorization": f"Bearer {KEY}"}, timeout=120) as client:
        for i in range(count):
            model = random.choice(models)
            r = client.post("/v1/chat/completions", json={
                "model": model,
                "max_tokens": 100,
                "messages": [{"role": "user", "content": random.choice(PROMPTS)}],
            })
            if r.status_code == 200:
                ok += 1
                g = r.json()["gateway"]
                note = " (fallback)" if g["fallback_used"] else ""
                print(f"{i + 1:>3} {model:<14} -> {g['deployment']:<28} ${g['cost']:.6f}{note}")
            else:
                failed += 1
                print(f"{i + 1:>3} {model:<14} -> HTTP {r.status_code}: {r.json()['error']['message'][:80]}")
    print(f"\nDone: {ok} ok, {failed} failed. Open the dashboard to see them.")


if __name__ == "__main__":
    main()
