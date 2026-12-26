"""Shows the savings optimizer at work against a running gateway. Everything is simulated: no keys, no real cost.

    uv run python scripts/demo_savings.py          # 2500 requests, then open the Savings page

The mock budget model is good at summaries and translations but often wrong at maths,
so the first two should move to it and maths should stay on the premium model.
"""

import os
import random
import sys
from concurrent.futures import ThreadPoolExecutor

import httpx
from dotenv import load_dotenv

load_dotenv()

URL = os.getenv("GATEWAY_URL", "http://localhost:8000")
KEY = os.getenv("GATEWAY_MASTER_KEY", "sk-master-change-me")
TEMPLATES = [
    "Summarize ticket {n}: the customer cannot log in after changing the password.",
    "Translate message {n} to French: your order has been shipped and arrives on Monday.",
    "Calculate the total for invoice {n}: 12 items at 45 each plus 18 percent tax.",
]


def main() -> None:
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 2500
    with httpx.Client(base_url=URL, headers={"Authorization": f"Bearer {KEY}"}, timeout=60) as client:

        def send(_: int) -> None:
            prompt = random.choice(TEMPLATES).format(n=random.randrange(10**9))
            client.post("/v1/chat/completions", json={
                "model": "mock-premium", "messages": [{"role": "user", "content": prompt}],
            }).raise_for_status()

        with ThreadPoolExecutor(4) as pool:
            for _ in pool.map(send, range(count)):
                pass
        report = client.get("/api/optimizer").raise_for_status().json()

    for exp in report["experiments"]:
        print(f"\n{exp['name']}: {exp['baseline']} -> {exp['candidate']} (simulated)")
        for s in exp["segments"]:
            print(f"  {s['task']:<15} {s['status']:<12} {s['share']:>4.0%} on the cheap model, "
                  f"net saving ${s['net_saving']:.4f}\n    {s['reason'] or 'collecting evidence'}")
    t = report["totals"]
    print(f"\nSaved ${t['gross_saving']:.4f} - testing ${t['overhead']:.4f} = net ${t['net_saving']:.4f}")


if __name__ == "__main__":
    main()
