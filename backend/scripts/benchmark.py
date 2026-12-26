"""Compares two real models on tasks with known answers, before you trust an experiment with live traffic.

    uv run python scripts/benchmark.py --baseline claude-sonnet --candidate groq-fast
    uv run python scripts/benchmark.py --baseline a --candidate b --judge c     # also checks the judge

Names come from config.yaml; no server is needed. Answers are graded by code, not by a model, so this
also shows how far a judge can be trusted. The tasks are generated (synthetic), so treat the result as a
first signal: your own traffic decides.
"""

import argparse
import asyncio
import json
import random
import re
import time
from datetime import date, timedelta
from pathlib import Path

import httpx

from gateway.config import load_config
from gateway.optimizer import quality
from gateway.optimizer.stats import lower_bound, upper_bound
from gateway.pricing import compute_cost
from gateway.router import AllDeploymentsFailedError, Router
from gateway.schemas import ChatRequest, fill_usage
from gateway.settings import Settings


def make_tasks(per_task: int, seed: int) -> list[dict]:
    rng, tasks = random.Random(seed), []

    def add(task: str, prompt: str, check, answer) -> None:
        tasks.append({"task": task, "prompt": prompt, "check": check, "answer": answer})

    def label_is(text, answer):
        found = re.findall(r"billing|login|delivery", text.lower())
        return bool(found) and set(found) == {answer}

    def number_is(text, answer):
        found = re.findall(r"-?\d+(?:\.\d+)?", text.replace(",", ""))
        return bool(found) and float(found[-1]) == answer

    def json_is(text, answer):
        match = re.search(r"\{.*\}", text, re.DOTALL)
        try:
            data = json.loads(match.group()) if match else None
        except ValueError:
            return False
        return isinstance(data, dict) and {k: str(v) for k, v in data.items()} == {k: str(v) for k, v in answer.items()}

    def list_is(text, answer):
        return [int(x) for x in re.findall(r"\d+", text)] == answer

    tickets = {
        "billing": ["I was charged twice for order {n}.", "My invoice {n} shows the wrong tax.",
                    "Refund for {n} has not reached my card."],
        "login": ["The reset code {n} never arrives, so I can't get into my account.",
                  "It says my password is wrong, ref {n}.", "Two-factor keeps rejecting code {n}."],
        "delivery": ["Parcel {n} is a week late.", "Tracking {n} says delivered but nothing came.",
                     "The courier left package {n} at the wrong house."],
    }
    for _ in range(per_task):
        n = rng.randrange(1000, 9999)
        label = rng.choice(list(tickets))
        add("classification", "Classify this support ticket as billing, login or delivery. Reply with one word.\n\n"
            + rng.choice(tickets[label]).format(n=n), label_is, label)

        name, city, qty = rng.choice(["Asha", "Ravi", "Meera", "John"]), rng.choice(["Pune", "Delhi", "Kochi"]), \
            rng.randrange(2, 40)
        add("extraction", 'Extract JSON with exactly the keys "name", "city", "quantity". Reply with JSON only.\n\n'
            f"Hi, {name} here. Order {n} should have {qty} chairs, not {qty + 3}. Ship them to {city}, please.",
            json_is, {"name": name, "city": city, "quantity": qty})

        a, b, c = rng.randrange(12, 60), rng.randrange(3, 20), rng.randrange(5, 90)
        add("math", f"A shop sells {b} boxes with {a} pens each, then {c} pens are returned. How many pens stay sold? "
            "Reply with only the number.", number_is, a * b - c)

        nums = rng.sample(range(10, 99), 6)
        add("sorting", f"Sort these numbers from largest to smallest: {', '.join(map(str, nums))}. "
            "Reply with only the numbers, separated by commas.", list_is, sorted(nums, reverse=True))
    return tasks


def make_hard_tasks(per_task: int, seed: int) -> list[dict]:
    """Several steps each, so that small models start to fail. Models may reason; the last line is graded."""
    rng, tasks = random.Random(seed), []
    ending = "\n\nThink it through briefly, then end with one line: ANSWER: <{}>"

    def add(task: str, prompt: str, form: str, answer: str) -> None:
        def check(text: str, expected: str) -> bool:
            found = re.findall(r"ANSWER:\s*(.+)", text.replace("*", ""))
            # The answer is graded, not the format: without the line, the last value in the text counts.
            pattern = r"\d+(?:\.\d+)?" if expected.isdigit() else r"\d{4}-\d\d-\d\d" if "-" in expected else (
                r"Asha|Ravi|Meera|John|Sara|Imran")
            values = re.findall(pattern, (found[-1] if found else text).replace(",", ""))
            if expected.isdigit():
                return bool(values) and float(values[0 if found else -1]) == float(expected)
            return bool(values) and values[-1] == expected

        tasks.append({"task": task, "prompt": prompt + ending.format(form), "check": check, "answer": answer})

    for _ in range(per_task):
        price, count = rng.randrange(4, 20) * 50, rng.randrange(3, 9)
        off, broken = rng.choice([10, 20, 30]), rng.randrange(1, 3)
        add("percentages", f"A chair costs {price} rupees. Someone orders {count} chairs with {off}% off. The day "
            f"before there were {count + 4} chairs in stock. {broken} of the ordered chairs arrive broken and are "
            "refunded at the discounted price. How many rupees does the customer pay in the end?", "whole number",
            str(price * (100 - off) * (count - broken) // 100))

        names = rng.sample(["Asha", "Ravi", "Meera", "John", "Sara", "Imran"], 5)
        clues = [f"{a} finished before {b}." for a, b in zip(names, names[1:], strict=False)]
        rng.shuffle(clues)
        place = rng.randrange(1, 4)
        rank = ["", "second", "third", "fourth"][place]
        add("ordering", f"Five people ran a race. {' '.join(clues)} Who came {rank}?", "name", names[place])

        start, days = date(2026, rng.randrange(1, 13), rng.randrange(1, 28)), rng.randrange(35, 120)
        add("dates", f"A licence starts on {start:%d %B %Y} and ends exactly {days} days later. "
            "On which date does it end?",
            "YYYY-MM-DD", (start + timedelta(days=days)).isoformat())

        a, b, c = (rng.randrange(3, 30) for _ in range(3))
        d, e = rng.randrange(1, a), rng.randrange(2, 12)
        add("changes", f"Order: {a} pens, {b} books, {c} bags. Email 1: remove {d} pens and add {e} books. "
            f"Email 2: ignore the change to the books, but double the bags. Email 3: add {e} more pens. "
            "How many items are in the final order, all together?", "whole number", str(a - d + e + b + 2 * c))
    return tasks


async def unload_local(client: httpx.AsyncClient, router: Router, name: str) -> None:
    """Frees an Ollama model's memory; two at once can exhaust a laptop's RAM."""
    for dep in router.config.deployments_for(name):
        if dep.provider == "ollama":
            base = (dep.api_base or "http://localhost:11434/v1").rstrip("/").removesuffix("/v1")
            await client.post(f"{base}/api/generate", json={"model": dep.model, "keep_alive": 0}, timeout=30)
            await asyncio.sleep(3)


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--baseline", required=True)
    p.add_argument("--candidate", required=True)
    p.add_argument("--judge")
    p.add_argument("--per-task", type=int, default=50)
    p.add_argument("--hard", action="store_true", help="harder questions, where small models start to fail")
    p.add_argument("--max-tokens", type=int, default=200)
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--rpm", type=float, default=0, help="most requests per minute per model, for free-tier limits")
    p.add_argument("--unload-every", type=int, default=0,
                   help="Ollama only: reload the model after this many prompts, because its memory use grows")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--config", type=Path, default=Settings().config_path)
    p.add_argument("--extra", type=json.loads, default={}, help='extra request fields, e.g. \'{"temperature": 0}\'')
    p.add_argument("--out", type=Path, help="write every answer to this JSON file")
    p.add_argument("--resume", type=Path, help="a file from --out: only ask the questions it has no answers for")
    args = p.parse_args()

    router, tasks = Router(load_config(args.config)), (
        make_hard_tasks if args.hard else make_tasks)(args.per_task, args.seed)
    done: list[dict] = []
    if args.resume:
        saved, missing = json.loads(args.resume.read_text()), []
        for t in tasks:
            match = next((o for o in saved if (o["task"], o["prompt"]) == (t["task"], t["prompt"])), None)
            if match:
                saved.remove(match)
                done.append(t | {role: match[role] | {"correct": t["check"](match[role]["text"], t["answer"])}
                                 for role in ("baseline", "candidate")})
            else:
                missing.append(t)
        tasks = missing
        print(f"{len(done)} questions reused from {args.resume.name}, {len(tasks)} to ask", flush=True)
    slots = {m: asyncio.Semaphore(args.concurrency) for m in (args.baseline, args.candidate, args.judge)}

    next_start: dict[str, float] = {}

    async def ask(model: str, prompt: str, max_tokens: int, extra: dict) -> dict:
        req = ChatRequest(**({"model": model, "max_tokens": max_tokens,
                              "messages": [{"role": "user", "content": prompt}]} | extra))
        async with slots[model]:
            if args.rpm:
                now = time.monotonic()
                start = max(now, next_start.get(model, now))
                next_start[model] = start + 60 / args.rpm
                await asyncio.sleep(start - now)
            started = time.perf_counter()
            try:
                route = await router.complete(req, chain=[model])
            except AllDeploymentsFailedError as e:
                return {"text": "", "cost": 0.0, "seconds": 0.0, "error": str(e)}
            usage = fill_usage(req, route.result.usage, route.result.content)
            return {"text": route.result.content, "cost": compute_cost(route.deployment, usage),
                    "seconds": time.perf_counter() - started}

    async with httpx.AsyncClient() as client:
        router.client = client
        async def run(role: str) -> None:
            started = time.perf_counter()
            answers = []
            step = args.unload_every or len(tasks) or 1
            for i in range(0, len(tasks), step):
                answers += await asyncio.gather(
                    *(ask(getattr(args, role), t["prompt"], args.max_tokens, args.extra) for t in tasks[i:i + step]))
                await unload_local(client, router, getattr(args, role))
            for t, answer in zip(tasks, answers, strict=True):
                t[role] = answer | {"correct": t["check"](answer["text"], t["answer"])}
            errors = [a["error"] for a in answers if "error" in a]
            print(f"{role} {getattr(args, role)}: {len(tasks)} answers in {time.perf_counter() - started:.0f}s"
                  + (f", {len(errors)} FAILED: {errors[0]}" if errors else ""), flush=True)
            if tasks and len(errors) == len(tasks):
                raise SystemExit(1)

        deps = [d for m in (args.baseline, args.candidate) for d in router.config.deployments_for(m)]
        if any(d.provider == "ollama" for d in deps):
            await run("baseline")  # local: one model in memory at a time
            await run("candidate")
        else:
            await asyncio.gather(run("baseline"), run("candidate"))
        answered = [t for t in tasks if "error" not in t["baseline"] and "error" not in t["candidate"]]
        if len(answered) < len(tasks):
            print(f"{len(tasks) - len(answered)} questions left out because a call failed")
        tasks = done + answered

        judged = [t for t in tasks if args.judge and t["baseline"]["correct"] != t["candidate"]["correct"]]
        for t in judged:
            req = ChatRequest(model="x", messages=[{"role": "user", "content": t["prompt"]}])

            async def ask_judge(prompt: str) -> str:
                return (await ask(args.judge, prompt, 1024, {}))["text"]

            result = await quality.score(req, t["baseline"]["text"], t["candidate"]["text"], ask_judge)
            t["verdict"] = result.verdict

    print(f"\n{'task':<16}{'n':>4}{'baseline':>10}{'candidate':>11}{'at least as good':>18}   95% interval")
    for name in [*dict.fromkeys(t["task"] for t in tasks), "all"]:
        rows = [t for t in tasks if name in (t["task"], "all")]
        n = len(rows)
        passes = sum(t["candidate"]["correct"] or not t["baseline"]["correct"] for t in rows)
        print(f"{name:<16}{n:>4}{sum(t['baseline']['correct'] for t in rows) / n:>10.0%}"
              f"{sum(t['candidate']['correct'] for t in rows) / n:>11.0%}{passes / n:>18.0%}"
              f"   {lower_bound(passes, n, 0.025):.0%} to {upper_bound(passes, n, 0.025):.0%}")
    for role in ("baseline", "candidate"):
        cost, secs = (sum(t[role][k] for t in tasks) for k in ("cost", "seconds"))
        print(f"{role}: ${cost:.6f} total, {secs / len(tasks):.1f}s per answer")
    if judged:
        right = sum(t["verdict"] == ("worse" if t["baseline"]["correct"] else "better") for t in judged)
        missed = sum(t["baseline"]["correct"] and t["verdict"] != "worse" for t in judged)
        bad = sum(t["baseline"]["correct"] for t in judged)
        print(f"judge {args.judge}: right on {right}/{len(judged)} pairs where only one answer was correct; "
              f"missed {missed}/{bad} bad candidate answers")
    if args.out:
        args.out.write_text(json.dumps([{k: v for k, v in t.items() if k != "check"} for t in tasks], indent=1))


if __name__ == "__main__":
    asyncio.run(main())
