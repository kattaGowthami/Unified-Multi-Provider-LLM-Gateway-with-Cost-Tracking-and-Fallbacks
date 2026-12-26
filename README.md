# Unified Multi-Provider LLM Gateway

[![CI](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/actions/workflows/ci.yml/badge.svg)](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/actions/workflows/ci.yml)
[![Docs](https://img.shields.io/badge/docs-website-blue)](https://kattagowthami.github.io/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
![Python](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-Vite-61DAFB?logo=react&logoColor=black)
![SQLite](https://img.shields.io/badge/SQLite-003B57?logo=sqlite&logoColor=white)
![uv](https://img.shields.io/badge/uv-managed-DE5FE9)

**An LLM gateway that moves traffic to cheaper models only where it can prove quality holds, and moves it back if
quality drops.** Behind one OpenAI-compatible API you also get retries and fallbacks, the dollar cost of every request,
per-team keys with budgets, and a dashboard.

Apps call one URL in the OpenAI format. The gateway routes each request to **Groq, OpenAI, Anthropic (Claude),
Google Gemini, OpenRouter, Together, Mistral, DeepSeek, Ollama** or any OpenAI-compatible server, translating the
request and the reply. When a provider rate-limits or goes down, it **retries, cools the deployment down, and falls
back** along a configured chain, so the app still gets an answer. Every request is logged with tokens, cost, latency
and the deployment that served it. It rebuilds the core of the [LiteLLM](https://github.com/BerriAI/litellm) proxy in
about 5,000 readable lines, and adds a savings optimizer.

📖 **[Documentation website](https://kattagowthami.github.io/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/)**:
overview and key terms, how a request flows, a guide to every file, setup, provider recipes and the API reference
(also in [`docs/`](docs/README.md)).

![Live demo: the path of each request when a model dies or a limit is reached](docs/images/live-demo.png)

| Savings: moved only where quality is proven | Dashboard |
|---|---|
| ![Savings page](docs/images/savings.png) | ![Dashboard](docs/images/dashboard.png) |

*Screenshots show simulated models.*

## Savings optimizer

Teams overpay for premium models because they can't tell which requests a cheap one handles just as well. The gateway
finds out on real traffic:

1. **Shadow test:** a sample of requests is also answered by the cheap model, in the background.
2. **Score:** exact checks where possible, otherwise a judge model that sees both answers in both orders.
3. **Roll out:** each task type moves 5% → 25% → 100% only when a confidence bound clears the target.
4. **Roll back:** automatically, if quality drops or stays unproven.

**First benchmark on real models** (Groq, 26 Dec 2026): on 92 short questions with known answers, `gpt-oss-20b` matched
`gpt-oss-120b` on every one (95% interval: at least as good on 96% to 100%) at **30% lower cost**. The questions are
generated and easy, so this is a first signal, not a result on live traffic. The rollout and rollback have so far been
run only with simulated models.

**On harder questions the task type decides everything:** a free 3B model on a laptop scored 92% on percentages but 0% on
following changes to an order, where Gemini scored 100% on both (12 questions each). This is why traffic moves per task
type. [Details](docs/08-savings-optimizer.md#first-benchmark).

Try it with no API keys: `uv run python scripts/demo_savings.py` (simulated models). Method, formulas and limits:
[guide 8](docs/08-savings-optimizer.md).

## See it work

**Live demo** in the dashboard runs six cases with one click and draws the path of every request: two teams asking the same
question, a repeat, a dead model, a model at its limit, a team at its limit, and everything down. It needs no API keys.
[What happens in each](docs/10-live-demo.md).

New to the project? The [technical guide](docs/11-technical-guide.md) explains it from a simple story to every function,
with diagrams.

## Built for free tiers

Set each model's limits and the gateway moves to the next one before a limit is hit, waits when a provider says so, and
answers repeats from a cache. Local Ollama models are the last backup. [Guide 9](docs/09-free-tiers.md).

**Measured on free keys** (26 Dec 2026), the same 96 questions at 18 per minute:

| | Answered | Failed |
|---|---|---|
| One Groq model on its own | 53 | 43 (rate limits) |
| Groq → Gemini → smaller Groq model, with quota awareness | **96** | **0** |

All 96 answers were correct. [Details](docs/09-free-tiers.md#test-your-setup).

## Architecture

```mermaid
flowchart LR
    APP["Your apps<br/>OpenAI SDK · curl · LangChain"] -- "POST /v1/chat/completions<br/>(JSON or SSE stream)" --> AUTH

    subgraph GW["Gateway (FastAPI)"]
        direction TB
        AUTH["Auth<br/>master / virtual key<br/>budget · allowed models"] --> R["Router<br/>weighted load balancing<br/>retries · cooldowns"]
        R --> AD["Provider adapters<br/>OpenAI-compatible · Claude · Gemini · mock"]
        AD -- "429 / 5xx / timeout" --> R
        R -- "all deployments failed" --> FB["Fallback chain<br/>next model"] --> R
        AD --> COST["Cost<br/>tokens × price"]
    end

    AD -. HTTPS .-> P[("Groq · OpenAI · Anthropic<br/>Gemini · OpenRouter · Ollama · …")]
    COST --> DB[("SQLite<br/>request log · keys · spend")]
    UI["React dashboard<br/>spend · logs · keys · playground"] -- "/api/*" --> DB
```

## Design decisions

| Decision | Why |
|---|---|
| **OpenAI format in, OpenAI format out** | every SDK and framework already speaks it; switching provider is a config change, not a code change |
| **Model names are aliases** (`groq-chat`, `cheap`) mapped to deployments in `config.yaml` | apps never hard-code a provider; one name can load-balance over several keys or providers |
| **Retryable vs. non-retryable errors** | 5xx and timeouts are retried with backoff; a 429 waits as long as the provider asks; a 400 or a missing key moves straight to the fallback instead of wasting time |
| **Cooldowns instead of health checks** | a deployment that just failed is tried last for 30 s, which needs no background job and no extra provider calls |
| **Streams fall back until the first chunk** | after text has reached the client it can't be taken back, so the router commits only once a provider has started answering |
| **Cost computed and stored per request** | spend by model, provider, key and day is a SQL `GROUP BY`, and budgets are enforced from the same numbers |
| **Virtual keys stored as SHA-256 hashes** | a leaked database doesn't leak working keys; the full key is shown once |
| **Thin adapters over raw HTTP (httpx)** | no provider SDKs to keep in sync; each adapter is one small file and is tested against a fake HTTP server |
| **SQLite + one Docker image** | nothing else to install or run; enough for a team-sized gateway |
| **Mock provider** | the whole system, including fallbacks, can be demoed and tested with no keys and no network |

## Features

- **Savings optimizer**: shadow tests, evidence-based rollout, automatic rollback, net savings, blind human review
- **11 provider adapters** behind one OpenAI-compatible endpoint, with streaming for all of them
- **Fallback chains** per model and per request; **retries** with exponential backoff; **cooldowns**
- **Weighted load balancing** across deployments that share a name
- **Cost tracking**: built-in price table, overridable per model; cost returned in every response
- **Virtual keys** with USD **budgets** and **model allow-lists**; instant revoke
- **Dashboard**: spend and request charts, request logs, key management, model status, chat playground, light/dark
- **Hot reload** of `config.yaml` without restarting
- **Free-tier friendly**: per-model quotas, switching before a limit is hit, waiting, answer cache, local models
- **Tool calling** across providers, and **embeddings** for RAG apps
- **Rate limits per key** and a default model per team
- **104 offline tests**, ruff, CI, Docker, MkDocs documentation site

Full list: [docs/features.md](docs/features.md)

## Quick start

Needs [uv](https://docs.astral.sh/uv/) and Node.js 20.19 or newer.

```bash
# 1. Backend
cd backend
uv sync                         # creates .venv and installs everything
cp .env.example .env            # set GATEWAY_MASTER_KEY; add provider keys you have (all optional)
uv run gateway                  # http://localhost:8000  (API docs at /docs)

# 2. Dashboard (second terminal)
cd frontend
npm install
npm run dev                     # http://localhost:5173, sign in with the master key

# 3. Some traffic for the charts (works with no provider keys)
cd backend
uv run python scripts/demo_traffic.py
```

Or everything in one container: `docker compose up --build` → http://localhost:8000.
Details and troubleshooting: [setup guide](docs/04-setup-and-commands.md).

## Use it from your code

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="sk-gw-...")   # a virtual key
reply = client.chat.completions.create(
    model="groq-chat",                                   # a name from config.yaml
    messages=[{"role": "user", "content": "Hello!"}],
)
print(reply.choices[0].message.content)
```

Every response says what happened:

```jsonc
"gateway": {"deployment": "mock/mock-small", "cost": 0.000013, "fallback_used": true, "attempts": 3}
```

## Configure models

```yaml
# backend/config.yaml
models:
  - name: groq-chat
    provider: groq
    model: openai/gpt-oss-120b
    api_key: env:GROQ_API_KEY          # value comes from backend/.env
  - name: claude-sonnet
    provider: anthropic
    model: claude-sonnet-5-5
    api_key: env:ANTHROPIC_API_KEY

fallbacks:
  groq-chat: [claude-sonnet]

router:
  num_retries: 1
  cooldown_seconds: 30
```

Recipes for every provider, load balancing and prices: [configuration guide](docs/05-configuration-and-providers.md).

## Project layout

```
backend/                 Python 3.12 · FastAPI · uv
  config.yaml            models, fallbacks, router settings
  src/gateway/           main.py · router.py · pricing.py · database.py · auth.py · api/ · providers/
  tests/                 pytest, runs offline
frontend/                React 19 · Vite dashboard (no UI or chart libraries)
docs/                    MkDocs documentation site
Dockerfile               one image: API + built dashboard
```

Every file explained: [codebase guide](docs/03-codebase-guide.md).

## Tests

```bash
cd backend
uv run pytest              # 104 tests, ~12 s, no network or API keys
uv run ruff check src scripts tests
```

They cover routing, retries, fallbacks, cooldowns, load balancing, streaming, cost math, budgets, key permissions and
each provider's request/response translation.

## Compared with LiteLLM

| | This project | LiteLLM |
|---|---|---|
| OpenAI-compatible proxy, fallbacks, retries, cooldowns, load balancing | ✓ | ✓ (more routing strategies) |
| Moves traffic to a cheaper model on statistical evidence, with rollback | ✓ | not compared |
| Cost tracking, per-key budgets | ✓ | ✓ (also teams, users, orgs) |
| Providers | 11 adapters | 100+ |
| Endpoints | chat completions, embeddings | chat, embeddings, images, audio, … |
| Tool calls | ✓ | ✓ |
| Images | OpenAI-compatible providers only | ✓ |
| Storage | SQLite | Postgres, Redis |
| Size | ~5,000 lines | very large |

Possible next steps: Redis and Postgres for multi-instance deployments, Prometheus metrics.

## License

[MIT](LICENSE)
