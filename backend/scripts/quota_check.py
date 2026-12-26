"""Can your free tiers carry a steady stream of requests? Sends real questions through the router and reports
who answered, how many failed, and how many calls were wasted on rate-limit errors.

    uv run python scripts/quota_check.py --model groq-chat                 # 96 questions, 18 per minute
    uv run python scripts/quota_check.py --model groq-chat --alone         # without fallbacks, to compare

This uses your daily quota. Local (Ollama) backups are left out unless you add --local.
"""

import argparse
import asyncio
from collections import Counter

import httpx
from benchmark import make_tasks

from gateway.config import load_config
from gateway.database import Database
from gateway.limits import Limits
from gateway.router import AllDeploymentsFailedError, Router
from gateway.schemas import ChatRequest
from gateway.settings import Settings


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--model", required=True)
    p.add_argument("--per-task", type=int, default=24, help="questions per task type (4 types)")
    p.add_argument("--rpm", type=float, default=18)
    p.add_argument("--max-tokens", type=int, default=300)
    p.add_argument("--alone", action="store_true", help="no fallbacks")
    p.add_argument("--local", action="store_true", help="allow Ollama models as backups")
    args = p.parse_args()

    settings = Settings()
    config = load_config(settings.config_path)
    if not args.local:
        config.deployments = [d for d in config.deployments if d.provider != "ollama"]
    router = Router(config, limits=Limits(Database(settings.db_path)))  # shares the gateway's daily counts
    served, correct, limited, errors = Counter(), Counter(), 0, []

    async def ask(number: int, task: dict) -> None:
        nonlocal limited
        await asyncio.sleep(number * 60 / args.rpm)
        req = ChatRequest(model=args.model, max_tokens=args.max_tokens,
                          messages=[{"role": "user", "content": task["prompt"]}])
        try:
            route = await router.complete(req, chain=[args.model] if args.alone else None)
        except AllDeploymentsFailedError as e:
            errors.append(str(e))
            limited += sum(a.status_code == 429 for a in e.attempts)
            return
        limited += sum(a.status_code == 429 for a in route.attempts)
        served[route.deployment.name] += 1
        correct[route.deployment.name] += task["check"](route.result.content, task["answer"])

    tasks = make_tasks(args.per_task, seed=7)
    async with httpx.AsyncClient() as client:
        router.client = client
        await asyncio.gather(*(ask(i, t) for i, t in enumerate(tasks)))

    print(f"{len(tasks)} questions at {args.rpm:g} per minute: {sum(served.values())} answered, {len(errors)} failed")
    for name, n in served.most_common():
        print(f"  {name:<14} answered {n:>3}, {correct[name]} correct")
    print(f"calls wasted on rate-limit errors: {limited}")
    if errors:
        print("last error:", errors[-1][:400])


if __name__ == "__main__":
    asyncio.run(main())
