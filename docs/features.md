# Features

Everything the gateway does today, grouped by what it is for. Each item links to the page that explains it.

## One API for every provider

| Feature | What it means for the user |
|---|---|
| **OpenAI-compatible endpoint** | Any app that already talks to OpenAI (the official SDKs, LangChain, LlamaIndex, curl) works by changing only the base URL and the API key. |
| **11 provider adapters** | OpenAI, Anthropic (Claude), Google Gemini, Groq, OpenRouter, Together, Mistral, DeepSeek, Ollama, any OpenAI-compatible server (vLLM, LM Studio…), and an offline mock. See [guide 5](05-configuration-and-providers.md). |
| **Format translation** | Requests arrive in OpenAI format; the gateway rewrites them for Claude's Messages API and Gemini's `generateContent`, and converts the replies back. Your app never sees the difference. |
| **Model aliases** | Clients ask for a name you choose (`groq-chat`, `cheap`, `best`). Swapping the model behind a name is a one-line change in `config.yaml`, with no app redeploys. |
| **Streaming** | `"stream": true` returns tokens as they are generated (Server-Sent Events), for every provider. |

## Reliability

| Feature | What it means |
|---|---|
| **Retries with backoff** | Temporary errors (rate limit 429, server errors 5xx, timeouts) are retried on the same deployment, waiting a little longer each time. |
| **Fallback chains** | If every deployment of a model fails, the gateway tries the next model in its chain: `gpt-4o-mini → claude-sonnet → gemini-flash`. The client still gets one normal answer. [How it works](02-how-it-works.md#4-fallbacks). |
| **Per-request fallbacks** | A client can add extra fallbacks for one request: `"fallbacks": ["groq-chat"]`. |
| **Cooldowns** | A deployment that just failed is tried *last* for 30 seconds, so the next requests don't wait on it. |
| **Load balancing** | Several deployments can share one name (two API keys, or two providers serving the same model). Traffic is split between them by `weight`. |
| **Fail fast on config errors** | A missing API key or a bad request (400) is not retried. The gateway moves straight to the fallback. |

## Cost tracking

| Feature | What it means |
|---|---|
| **Cost of every request** | `prompt tokens × input price + completion tokens × output price`, in USD, stored with the request. |
| **Built-in price table** | Prices for common OpenAI, Claude, Gemini and Groq models. Override any price in `config.yaml`. |
| **Cost in the response** | Each response carries a `gateway` block (and `x-gateway-cost` header) with the cost, the deployment used, attempts, and whether a fallback served it. |
| **Token estimates** | If a provider doesn't report usage, tokens are estimated (≈4 characters per token) so cost is never silently missing. |

## Access control and budgets

| Feature | What it means |
|---|---|
| **Master key** | One admin key (`GATEWAY_MASTER_KEY`) for the dashboard and admin API. |
| **Virtual keys** | Create a `sk-gw-…` key per app or team in the dashboard. Keys are stored as SHA-256 hashes; the full key is shown once. |
| **Budgets** | Give a key a spending limit in USD. Once it is reached, the key's requests get HTTP **402**. |
| **Model allow-lists** | Limit a key to certain models (for example, only the cheap ones). `/v1/models` lists only what the key may use. |
| **Revoke** | Turn off a key instantly. |

## Dashboard

| Page | What you see |
|---|---|
| **Dashboard** | Total spend, requests, success rate, tokens and average latency for the last 24 h / 7 / 30 days; spend by model, provider and key; requests per day. Refreshes every 10 s. |
| **Playground** | Chat with any configured model, streaming or not. Each reply shows the deployment, tokens, cost, and a badge when a fallback answered. |
| **Logs** | Every request: time, key, requested model, the deployment that served it, tokens, cost, latency, status. Click a row for the error text and attempt count. Filter by model and status. |
| **API keys** | Create keys with a budget and allowed models, see spend against budget, revoke. |
| **Models** | Every deployment with its prices and status (ready / no API key / cooling down), the fallback chains, the router settings, and a **Reload config.yaml** button. |
| **Light and dark mode** | Follows your system setting, or pick one. |

## Engineering

| Feature | What it means |
|---|---|
| **Small and readable** | About 2,400 lines across backend and dashboard; one file per concept. See the [codebase guide](03-codebase-guide.md). |
| **Offline test suite** | 23 pytest tests use the mock provider and fake HTTP servers, so they need no network and no API keys. |
| **uv-managed Python** | One command (`uv sync`) creates the environment from a lock file. |
| **CI** | GitHub Actions runs ruff, the tests, the frontend lint and build, and the Docker build on every push. |
| **One Docker image** | The API and the built dashboard ship together; SQLite lives on a volume. See [guide 7](07-deployment.md). |
