# 6. API reference

Base URL: `http://localhost:8000`. Interactive docs (try every endpoint in the browser): http://localhost:8000/docs

Send the key as `Authorization: Bearer <key>` (or `x-api-key: <key>`).

| Method | Path | Key | Purpose |
|---|---|---|---|
| POST | `/v1/chat/completions` | any | Chat, OpenAI-compatible, with optional streaming |
| GET | `/v1/models` | any | Models this key may use |
| GET | `/api/health` | none | Health check |
| GET | `/api/me` | master | Check that a key is the master key (used by the dashboard login) |
| GET | `/api/stats` | master | Totals and breakdowns for the dashboard |
| GET | `/api/logs` | master | The request log |
| GET | `/api/models` | master | Deployments, prices, status, fallbacks, router settings |
| POST | `/api/config/reload` | master | Re-read `config.yaml` |
| GET | `/api/keys` | master | List virtual keys |
| POST | `/api/keys` | master | Create a virtual key |
| DELETE | `/api/keys/{id}` | master | Revoke a virtual key |

---

## `POST /v1/chat/completions`

### Request

The OpenAI chat format. The gateway reads these fields; any others are passed to OpenAI-compatible providers as-is.

| Field | Type | Meaning |
|---|---|---|
| `model` | string, required | A model name from `config.yaml` |
| `messages` | list, required | `[{"role": "system" \| "user" \| "assistant", "content": "..."}]`. `content` may also be a list of `{"type": "text", "text": "..."}` parts. |
| `max_tokens` | int | Maximum completion tokens |
| `temperature`, `top_p` | float | Sampling settings (not sent to Claude) |
| `stop` | string or list | Stop sequences |
| `stream` | bool | `true` for Server-Sent Events |
| `user` | string | Passed through to OpenAI-compatible providers |
| `fallbacks` | list of strings | **Gateway extension**: extra fallback models for this request only |

### Response

```json
{
  "id": "chatcmpl-994716e553384133a2fba3cc",
  "object": "chat.completion",
  "created": 1797417632,
  "model": "mock-chat",
  "choices": [{"index": 0, "message": {"role": "assistant", "content": "..."}, "finish_reason": "stop"}],
  "usage": {"prompt_tokens": 1, "completion_tokens": 6, "total_tokens": 7},
  "gateway": {"deployment": "mock/mock-small", "cost": 0.000013, "fallback_used": false, "attempts": 1}
}
```

- `model` is the model that **answered**, which differs from the request when a fallback was used.
- `finish_reason`: `stop`, `length` (hit `max_tokens`), `content_filter`, `tool_calls`.
- Headers: `x-gateway-model`, `x-gateway-deployment`, `x-gateway-fallback`, `x-gateway-attempts`, `x-gateway-cost`.

### Streaming response

`Content-Type: text/event-stream`. A role chunk, one chunk per piece of text, a chunk with `finish_reason`, a final
chunk with `usage` and `gateway`, then `data: [DONE]`. See [How it works § 6](02-how-it-works.md#6-streaming).

### Examples

Python (`openai` package):

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="sk-gw-...")

reply = client.chat.completions.create(
    model="groq-chat",
    messages=[{"role": "user", "content": "Hello!"}],
    extra_body={"fallbacks": ["mock-chat"]},     # optional gateway extension
)
print(reply.choices[0].message.content)

for chunk in client.chat.completions.create(model="groq-chat", stream=True,
                                            messages=[{"role": "user", "content": "Count to 5"}]):
    if chunk.choices:
        print(chunk.choices[0].delta.content or "", end="")
```

JavaScript (`openai` package):

```javascript
import OpenAI from "openai"
const client = new OpenAI({ baseURL: "http://localhost:8000/v1", apiKey: "sk-gw-..." })
const reply = await client.chat.completions.create({
  model: "groq-chat",
  messages: [{ role: "user", content: "Hello!" }],
})
console.log(reply.choices[0].message.content)
```

---

### Tools, `auto` and extra headers

`tools` and `tool_choice` work as in the OpenAI API. `"model": "auto"` uses the default model of the API key.

| Request header | Effect |
|---|---|
| `x-gateway-cache: off` | don't use the cache |
| `x-gateway-trace: on` | adds `gateway.trace`: every model that was considered, and what happened |
| `x-gateway-task: refunds` | names the task type for the savings optimizer |
| `x-gateway-optimize: off` | skips the savings optimizer |

---

## `POST /v1/embeddings`

```json
{"model": "local-embed", "input": ["first text", "second text"]}
```

`input` is a text or a list of texts; token lists are not supported (in LangChain, set
`check_embedding_ctx_length=False`). Optional: `dimensions`, `encoding_format` (`float` or `base64`).

---

## `GET /v1/models`

```json
{"object": "list", "data": [{"id": "groq-chat", "object": "model", "owned_by": "gateway"}, ...]}
```

A key with an allowed-model list sees only those models.

---

## Admin endpoints

### `GET /api/health`

`{"status": "ok", "models": 7, "deployments": 7}`. No key needed; use it for uptime checks.

### `GET /api/stats?days=7`

`days`: 1–90. Returns:

| Field | Contents |
|---|---|
| `totals` | `requests`, `successes`, `errors`, `fallbacks`, `cost`, `prompt_tokens`, `completion_tokens`, `avg_latency_ms` (successful requests only) |
| `by_model` | per model that answered: `requests`, `cost`, `tokens`, `errors` |
| `by_provider` | per provider: `requests`, `cost` |
| `by_key` | per key name (`master` for the master key): `requests`, `cost` |
| `by_day` | one entry per day, including empty days: `day`, `requests`, `errors`, `cost` |

### `GET /api/logs?limit=50&offset=0&model=&status=`

| Parameter | Meaning |
|---|---|
| `limit` | 1–500 rows (default 50) |
| `offset` | rows to skip, for paging |
| `model` | matches the requested *or* the answering model |
| `status` | `success` or `error` |

Returns `{"total": 123, "items": [...]}`, newest first. Each item has every column of `request_logs`
([How it works § 8](02-how-it-works.md#8-logging-databasepy)).

### `GET /api/models`

```json
{
  "deployments": [{"name": "groq-chat", "provider": "groq", "model": "openai/gpt-oss-120b", "api_base": null,
                   "has_api_key": true, "input_cost_per_1m": 0.15, "output_cost_per_1m": 0.75,
                   "weight": 1, "cooling_down": false,
                   "quota": {"limits": {"rpm": 10}, "used": {"rpm": 3, ...}, "blocked_seconds": 0}}],
  "fallbacks": {"groq-chat": ["gemini-flash", "groq-fast", "local"]},
  "router": {"num_retries": 1, "timeout": 60, "retry_backoff": 0.5, "cooldown_seconds": 30},
  "supported_providers": ["anthropic", "deepseek", "gemini", ...]
}
```

### `POST /api/config/reload`

Re-reads `config.yaml`. Returns `{"status": "reloaded", "models": [...]}`, or **400** with the parse error (the old
config stays active).

### `GET /api/optimizer`

Savings totals, every experiment with its task types and evidence, the latest decisions, and judge agreement.
See [guide 8](08-savings-optimizer.md).

### `POST /api/optimizer/{experiment}/{task}/{action}`

`action`: `promote`, `rollback` or `restart`. **404** for an unknown experiment or task, **409** if the action doesn't fit
the current state.

### `GET /api/optimizer/review` and `POST /api/optimizer/review/{id}`

The first returns one stored comparison, `{"pair": {id, task, prompt, a, b}}`, or `{"pair": null}`. The second takes
`{"winner": "a" | "b" | "tie"}` and returns your verdict next to the judge's.

### `POST /api/keys`

```json
{"name": "team-search", "max_budget": 10.0, "models": ["groq-chat", "mock-chat"]}
```

`max_budget` (USD) and `models` are optional (`null` = no limit / all models). Returns **201** with the key record
plus `"key": "sk-gw-..."`. **This is the only time the full key is returned.**

Also optional: `rpm`, `rpd` (requests per minute and day) and `default_model` (what `auto` means).

### `PUT /api/keys/{id}/limits`

`{"rpm": 10, "rpd": null}` replaces both limits. `null` means no limit.

### `PUT /api/models/{name}/outage`

`{"down": true}` makes every call to a model fail, to test the fallbacks. `{"down": false}` ends it.

### `GET /api/keys`

A list of `{id, name, key_preview, max_budget, spend, models, revoked, created_at}`, newest first. The hash is never returned.

### `DELETE /api/keys/{id}`

`{"status": "revoked", "id": 3}`, or **404**. Revoked keys stay in the list (and in the logs) but stop working at once.

---

## Errors

Every error has OpenAI's shape, so OpenAI SDKs raise them with a readable message:

```json
{"error": {"message": "Budget exceeded for key 'team-a': spent $0.0123 of $0.0100.", "type": "budget_exceeded", "code": 402}}
```

| Status | `type` | When |
|---|---|---|
| 400 | `all_deployments_failed` | every deployment failed and the last provider said the request was invalid |
| 401 | `authentication_error` | no key, unknown key, or revoked key |
| 402 | `budget_exceeded` | the virtual key's spend reached its budget |
| 403 | `permission_error` | a virtual key calling an admin endpoint, or a model it isn't allowed to use |
| 404 | `not_found_error` | the model name isn't in `config.yaml` (or an unknown key id) |
| 422 | `invalid_request_error` | the body doesn't match the schema (for example `messages` missing) |
| 429 | `all_deployments_failed` | every deployment failed and the last one was rate-limited |
| 502 | `all_deployments_failed` | every deployment and fallback failed for any other reason; `attempts` lists each try |
