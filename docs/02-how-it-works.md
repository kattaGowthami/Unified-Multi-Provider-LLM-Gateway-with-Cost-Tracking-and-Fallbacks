# 2. How it works

This page follows one request from the moment a client sends it to the moment the cost lands in the dashboard.

## The big picture

```mermaid
flowchart LR
    C["Client<br/>OpenAI SDK · curl · app"] -- "POST /v1/chat/completions" --> A["Auth<br/>key · budget · model allowed?"]
    A --> R["Router<br/>pick deployment"]
    R --> P["Provider adapter<br/>translate request"]
    P -- HTTPS --> X[("Groq · OpenAI · Anthropic<br/>Gemini · Ollama · …")]
    X -- "error 429 / 5xx" --> R
    P -- reply --> CO["Cost<br/>tokens × price"]
    CO --> L[("SQLite<br/>request log · key spend")]
    CO -- "OpenAI-format answer" --> C
    D["React dashboard"] -- "/api/*" --> L
```

## 1. The request arrives

A client sends an ordinary OpenAI chat request. The only differences from calling OpenAI are the URL and the key:

```bash
curl http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer sk-gw-..." \
  -d '{"model": "groq-chat", "messages": [{"role": "user", "content": "hi"}]}'
```

FastAPI checks the body against `ChatRequest` (`schemas.py`). Unknown fields (like `tools`) are allowed and passed to
OpenAI-compatible providers unchanged.

## 2. Authentication and budgets (`auth.py`)

The key is read from `Authorization: Bearer …` (or `x-api-key`).

| Key | Result |
|---|---|
| none | **401** "Missing API key" |
| the master key | allowed, as admin |
| a virtual key, found and not revoked | allowed, as that key |
| a virtual key whose `spend ≥ max_budget` | **402** "Budget exceeded" |
| unknown or revoked | **401** |

Then the route checks the key's **allowed models**. A key limited to `["mock-chat"]` asking for `groq-chat` gets **403**.
Fallbacks follow the same list: models the key may not use are skipped.

!!! note "Budgets are checked before the request, charged after"
    The cost of a request is only known once the model has answered. So the budget check happens *before* a request
    and the spend is added *after* it. A key with $0.01 left can make one more request that costs $0.03; the
    next request is then refused.

## 3. Routing (`router.py`)

The router builds the list of models to try: the requested model, then its fallbacks from `config.yaml`, then any
`fallbacks` sent with this request (duplicates removed).

For each model, it orders that model's deployments:

1. **Weighted random**: a deployment with `weight: 3` is picked first three times as often as one with `weight: 1`.
   This spreads load across keys or providers.
2. **Healthy first**: deployments in **cooldown** go to the end of the list.

Then it tries them:

```mermaid
flowchart TD
    S["Next deployment"] --> T["Call provider"]
    T -- success --> OK["Return answer"]
    T -- error --> Q{"Retryable?<br/>429 · 5xx · timeout"}
    Q -- "no (400, missing key)" --> S
    Q -- yes --> CD["Put deployment in cooldown"]
    CD --> RT{"Retries left?"}
    RT -- "yes: wait 0.5 s, 1 s, …" --> T
    RT -- no --> S
    S -- "no deployments left<br/>for this model" --> FB{"Next model<br/>in fallback chain?"}
    FB -- yes --> S
    FB -- no --> E["All failed → 502 with every attempt"]
```

### Which errors are retried?

| Error | Retried on the same deployment? | Cooldown? |
|---|---|---|
| 429 rate limit | only if the provider does not say how long to wait; otherwise the next model is tried at once | yes, for as long as the provider asks |
| 500, 502, 503, 504… | yes | yes |
| timeout (shown as 408) | only if no other model is left | yes |
| connection refused / DNS (shown as 503) | yes | yes |
| 400 bad request | no, move on | no |
| 404 unknown or retired model at the provider | no, move on | yes |
| wrong API key (401, 403) | no, move on | yes |
| unreadable or empty answer | no, move on | no, unless the reply wasn't JSON at all |

`num_retries: 1` means **2 tries** per deployment. The wait doubles each time (`retry_backoff` 0.5 s → 1 s → 2 s).

## 4. Fallbacks

With this config:

```yaml
fallbacks:
  flaky-chat: [mock-chat]
```

a request for `flaky-chat` (a mock that always fails with 503) goes:

| Attempt | Deployment | Result |
|---|---|---|
| 1 | `mock/mock-broken` | 503 → retryable, cooldown, wait 0.5 s |
| 2 | `mock/mock-broken` | 503 → no retries left |
| 3 | `mock/mock-small` (fallback `mock-chat`) | ✓ success |

The client gets a normal answer with `"model": "mock-chat"` and `"gateway": {"fallback_used": true, "attempts": 3}`.
The log row records both the requested model (`flaky-chat`) and the one that answered (`mock-chat`).

If everything fails, the client gets an OpenAI-style error that lists every attempt:

```json
{"error": {"type": "all_deployments_failed", "code": 502,
  "message": "All deployments failed for model 'x' after 4 attempt(s). Last error: ...",
  "attempts": [{"deployment": "openai/gpt-4o-mini", "error": "No API key configured ...", "status_code": 401}, ...]}}
```

The status is **502** (bad gateway), except when the last provider said **400**, **422** or **429**: those are passed
through, so the client knows the problem is its request or the rate limit.

## 5. Provider adapters (`providers/`)

Each adapter turns the OpenAI-format request into the provider's own format, and the reply back:

| Adapter | What it translates |
|---|---|
| `openai_compat.py` | Almost nothing: OpenAI, Groq, OpenRouter, Together, Mistral, DeepSeek and Ollama all speak OpenAI's format. It swaps in the provider's model id and asks for usage in streams (`stream_options.include_usage`). |
| `anthropic.py` | System messages go to a separate `system` field; consecutive messages from the same role are merged (Claude requires alternating turns); `stop` → `stop_sequences`; `max_tokens` defaults to 4096 (required by Claude). `temperature` and `top_p` are dropped, because current Claude models reject them. `stop_reason` maps back (`end_turn` → `stop`, `max_tokens` → `length`). |
| `gemini.py` | Messages → `contents` with roles `user` / `model`; system → `systemInstruction`; settings → `generationConfig`. Usage comes from `usageMetadata`. |
| `mock.py` | No network. Echoes the last user message, with optional delay and failure rate. |

All adapters raise the same `ProviderError(message, status_code, retryable)`, so the router treats every provider
the same way.

## 6. Streaming

With `"stream": true` the answer comes back as Server-Sent Events:

```
data: {"choices":[{"delta":{"role":"assistant","content":""}}], ...}
data: {"choices":[{"delta":{"content":"Hello"}}], ...}
data: {"choices":[{"delta":{"content":" there"}}], ...}
data: {"choices":[{"delta":{},"finish_reason":"stop"}], ...}
data: {"choices":[], "usage":{...}, "gateway":{"cost":0.000013, ...}}
data: [DONE]
```

Fallbacks work for streams too, with one limit: the router waits for the **first chunk** before committing to a
deployment. If a provider fails before sending anything, the next one is tried. If it fails *after* text has started
flowing, the gateway can't take that text back; it sends an error event and logs the request as an error.

The last chunk carries `usage` and the `gateway` block, so streaming clients also get the cost.

## 7. Cost (`pricing.py`)

```
cost = prompt_tokens × input_price / 1,000,000  +  completion_tokens × output_price / 1,000,000
```

The price for a deployment is found in this order:

1. `input_cost_per_1m` / `output_cost_per_1m` on the deployment in `config.yaml`
2. `$0` for `mock` and `ollama` (they run on your own machine)
3. the built-in table, by provider model id (`gpt-4o-mini`)
4. the built-in table, by the part after the last `/` (`openai/gpt-4o-mini` on OpenRouter → `gpt-4o-mini`)
5. otherwise unknown → logged as $0

If a provider doesn't report token counts, they are estimated at about 4 characters per token.

## 8. Logging (`database.py`)

Every request, success or failure, becomes one row in SQLite (`backend/data/gateway.db`):

| Table | Holds |
|---|---|
| `request_logs` | time, key, requested model, model and deployment used, provider, prompt and completion tokens, cost, latency, status, error text, fallback used, number of attempts, stream or not |
| `api_keys` | name, SHA-256 hash of the key, a short preview (`sk-gw-AbCd...wxyz`), budget, spend so far, allowed models, revoked flag |

The dashboard reads these through the admin API (`/api/stats`, `/api/logs`, `/api/keys`). The full key is never
stored: only its hash, so a leaked database does not leak keys.

## 9. The response

The client gets OpenAI's response format plus a `gateway` block, and the same facts in headers:

| Header | Example |
|---|---|
| `x-gateway-model` | `mock-chat` (the model that answered) |
| `x-gateway-deployment` | `mock/mock-small` |
| `x-gateway-fallback` | `true` |
| `x-gateway-attempts` | `3` |
| `x-gateway-cost` | `0.00001300` (not sent for streams; it's in the last chunk) |

Next: [a tour of every file](03-codebase-guide.md).
