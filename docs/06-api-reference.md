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
                   "weight": 1, "cooling_down": false}],
  "fallbacks": {"groq-chat": ["groq-fast", "mock-chat"]},
  "router": {"num_retries": 1, "timeout": 60, "retry_backoff": 0.5, "cooldown_seconds": 30},
  "supported_providers": ["anthropic", "deepseek", "gemini", ...]
}
```

### `POST /api/config/reload`

Re-reads `config.yaml`. Returns `{"status": "reloaded", "models": [...]}`, or **400** with the parse error (the old
config stays active).

### `POST /api/keys`

```json
{"name": "team-search", "max_budget": 10.0, "models": ["groq-chat", "mock-chat"]}
```

`max_budget` (USD) and `models` are optional (`null` = no limit / all models). Returns **201** with the key record
plus `"key": "sk-gw-..."`. **This is the only time the full key is returned.**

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
