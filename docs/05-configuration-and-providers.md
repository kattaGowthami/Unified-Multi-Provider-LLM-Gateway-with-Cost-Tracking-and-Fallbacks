# 5. Configuration and providers

Two files control the gateway:

| File | What goes in it | Committed to git? |
|---|---|---|
| `backend/.env` | secrets: the master key and provider API keys | **no** (git-ignored) |
| `backend/config.yaml` | which models exist, how to reach them, fallback chains, router settings | yes |

`config.yaml` never contains a key directly. It points at one with `env:NAME`, and the value comes from `.env`.

---

## `backend/.env`

Copy `.env.example` to `.env`. Every variable is optional.

| Variable | Default | Meaning |
|---|---|---|
| `GATEWAY_MASTER_KEY` | `sk-master-change-me` | Admin key for the dashboard and admin API. **Change it** before anyone else can reach the gateway. |
| `GROQ_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, … | empty | Provider keys. You can use any variable name, as long as `config.yaml` refers to it. |
| `GATEWAY_CONFIG` | `backend/config.yaml` | Path of the config file |
| `GATEWAY_DB` | `backend/data/gateway.db` | Path of the SQLite database |
| `GATEWAY_HOST` | `0.0.0.0` | Address to listen on |
| `GATEWAY_PORT` | `8000` | Port to listen on |
| `GATEWAY_CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Browser origins allowed to call the API (comma-separated) |
| `GATEWAY_FRONTEND_DIST` | `frontend/dist` | Folder of the built dashboard to serve at `/` |

A `.env` in the project root is also read; `backend/.env` wins when both set the same variable.

---

## `backend/config.yaml`

It has three sections.

### `models`: the deployments

Each entry is one **deployment**.

| Field | Required | Meaning |
|---|---|---|
| `name` | ✓ | The model name clients send. Repeat a name to load-balance across deployments. |
| `provider` | ✓ | Which adapter: `openai`, `anthropic`, `gemini`, `groq`, `openrouter`, `together`, `mistral`, `deepseek`, `ollama`, `openai_compatible`, `mock` |
| `model` | ✓ | The provider's own model id |
| `api_key` | | `env:VAR_NAME` (or LiteLLM-style `os.environ/VAR_NAME`). Not needed for `ollama`, `openai_compatible` or `mock`. |
| `api_base` | | Override the provider URL. Required for `openai_compatible`. |
| `input_cost_per_1m` / `output_cost_per_1m` | | Price in USD per 1M tokens; overrides the built-in table |
| `weight` | | Share of traffic among deployments with the same name (default 1) |
| `timeout` | | Seconds for this deployment (default: `router.timeout`) |
| anything else | | Passed to the adapter as options (used by `mock`: `fail_rate`, `fail_status`, `latency_ms`, `reply`) |

### `fallbacks`: what to try when a model fails

```yaml
fallbacks:
  gpt-4o-mini: [claude-sonnet, gemini-flash, mock-chat]
```

Read it as: *if every deployment of `gpt-4o-mini` fails, try `claude-sonnet`, then `gemini-flash`, then `mock-chat`*.
Fallbacks are not followed recursively: `claude-sonnet`'s own fallback list is not used here. Put the whole chain in one line.

### `router`: retry behaviour

| Setting | Default | Meaning |
|---|---|---|
| `num_retries` | `1` | Extra tries on the same deployment for retryable errors (1 = 2 tries in total) |
| `timeout` | `60` | Seconds to wait for a provider |
| `retry_backoff` | `0.5` | Seconds before the first retry; doubles each time |
| `cooldown_seconds` | `30` | How long a deployment that just failed is tried last |

After editing `config.yaml`, click **Reload config.yaml** on the Models page (or `POST /api/config/reload`).
A broken file is rejected and the old config stays active.

---

## Provider recipes

Copy the block you need into `models:` and put the key in `.env`.

### Groq (fast, has a free tier)

Key: https://console.groq.com/keys → `GROQ_API_KEY=gsk_...`

```yaml
  - name: groq-chat
    provider: groq
    model: openai/gpt-oss-120b          # or llama-3.3-70b-versatile, llama-3.1-8b-instant
    api_key: env:GROQ_API_KEY
```

### OpenAI

Key: https://platform.openai.com/api-keys → `OPENAI_API_KEY=sk-...`

```yaml
  - name: gpt-4o-mini
    provider: openai
    model: gpt-4o-mini
    api_key: env:OPENAI_API_KEY
```

### Anthropic (Claude)

Key: https://console.anthropic.com → API keys → `ANTHROPIC_API_KEY=sk-ant-...`

```yaml
  - name: claude-sonnet
    provider: anthropic
    model: claude-sonnet-5-5            # or claude-opus-5-5, claude-haiku-5-5
    api_key: env:ANTHROPIC_API_KEY
```

The adapter does not forward `temperature` or `top_p` (current Claude models reject them), and uses `max_tokens: 4096`
when the client doesn't set one.

### Google Gemini

Key: https://aistudio.google.com/apikey → `GEMINI_API_KEY=...`

```yaml
  - name: gemini-flash
    provider: gemini
    model: gemini-2.5-flash             # or gemini-2.5-pro, gemini-2.0-flash
    api_key: env:GEMINI_API_KEY
```

### OpenRouter (hundreds of models with one key)

```yaml
  - name: llama-70b
    provider: openrouter
    model: meta-llama/llama-3.3-70b-instruct
    api_key: env:OPENROUTER_API_KEY
    input_cost_per_1m: 0.12             # OpenRouter ids are mostly not in the built-in price table
    output_cost_per_1m: 0.30
```

`together`, `mistral` and `deepseek` work the same way with their own keys.

### Ollama (free, runs on your machine)

```bash
ollama pull llama3.2
```

```yaml
  - name: local-llama
    provider: ollama
    model: llama3.2
    # api_base: http://host.docker.internal:11434/v1   # when the gateway runs in Docker
```

Local models cost $0 in the dashboard.

### Any OpenAI-compatible server (vLLM, LM Studio, llama.cpp, a company endpoint)

```yaml
  - name: my-server
    provider: openai_compatible
    api_base: http://my-server:8000/v1
    model: meta-llama/Llama-3.1-8B-Instruct
    api_key: env:MY_SERVER_KEY          # optional
    input_cost_per_1m: 0.10
    output_cost_per_1m: 0.10
```

### Mock (no key, no network)

```yaml
  - name: mock-chat
    provider: mock
    model: mock-small
    latency_ms: 150           # pretend to think for 150 ms
    fail_rate: 0.2            # fail 20% of calls (0 = never, 1 = always)
    fail_status: 429          # the error to fail with
    reply: "Fixed answer"     # default: echoes the last user message
    input_cost_per_1m: 1.0    # made-up prices so the dashboard shows costs
    output_cost_per_1m: 2.0
```

---

## Common setups

### Spread load over two Groq keys

```yaml
  - name: groq-chat
    provider: groq
    model: openai/gpt-oss-120b
    api_key: env:GROQ_KEY_A
  - name: groq-chat
    provider: groq
    model: openai/gpt-oss-120b
    api_key: env:GROQ_KEY_B
```

Requests alternate between the two (randomly, 50/50). When one key hits its rate limit, it cools down and the other takes over.

### Same model on two providers, prefer the cheaper one

```yaml
  - name: llama-70b
    provider: groq
    model: llama-3.3-70b-versatile
    api_key: env:GROQ_API_KEY
    weight: 4                 # ~80% of traffic
  - name: llama-70b
    provider: together
    model: meta-llama/Llama-3.3-70B-Instruct-Turbo
    api_key: env:TOGETHER_API_KEY
    weight: 1                 # ~20%, and the backup when Groq fails
```

### "Best effort" chain: quality first, never fail

```yaml
fallbacks:
  best: [good, cheap, local-llama]
```

---

## Prices

The built-in table is in `backend/src/gateway/pricing.py` (USD per 1M tokens). It covers common OpenAI, Claude,
Gemini and Groq models. **Provider prices change.** For any model whose cost matters to you, check the provider's
pricing page and set `input_cost_per_1m` / `output_cost_per_1m` in `config.yaml`. A model with no known price is
logged at $0, so check the **Models** page: it shows "unknown" for those.

To add a model to the table permanently, add a line to `DEFAULT_PRICES` in `pricing.py`.

## Adding a new provider

If it speaks the OpenAI format, add its URL to `DEFAULT_BASES` in `providers/openai_compat.py`. That's all.

Otherwise:

1. Create `backend/src/gateway/providers/myprovider.py` with a class that subclasses `Provider` and implements
   `chat()` (returns `ChatResult`) and `stream()` (yields `StreamChunk`s). Use `post_json()` and `stream_sse()` from
   `base.py`: they already turn HTTP errors into `ProviderError`s that the router understands.
2. Register it in `providers/__init__.py`.
3. Add a test in `tests/test_core.py` using `httpx.MockTransport` (see `test_gemini_adapter`).
4. Use `provider: myprovider` in `config.yaml`.

Next: [the API reference](06-api-reference.md).
