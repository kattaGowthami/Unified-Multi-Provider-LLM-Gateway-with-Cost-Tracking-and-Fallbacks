# 9. Free tiers and local models

Free API keys come with small limits: a Groq key might allow 10 requests a minute and 100 a day. This page is about
running real apps inside such limits.

## What the gateway does

| Situation | What happens |
|---|---|
| A model is at its limit | It is skipped **without a call**, and the next model in the fallback chain answers. The reply lists it under `gateway.skipped`. |
| The provider still says 429 | The gateway reads how long to wait ("try again in 6s") and leaves that model alone until then. |
| Every model is at its limit | The request waits up to `max_wait` seconds for a place. After that the client gets **429** with a `Retry-After` header. |
| The same request comes twice | It is answered from the [cache](#cache) and uses no quota. |
| The savings optimizer runs tests | Tests may use at most half of each limit. Running out of quota never counts as bad quality. |

## Set the limits

```yaml
  - name: groq-chat
    provider: groq
    model: openai/gpt-oss-120b
    api_key: env:GROQ_API_KEY
    limits: {rpm: 10, rpd: 100, tpm: 8000}

  - name: local
    provider: ollama
    model: qwen2.5:3b
    limits: {concurrent: 1}
```

| Limit | Meaning |
|---|---|
| `rpm` | requests per minute |
| `rpd` | requests per day, counted over the last 24 hours and kept across restarts |
| `tpm` | tokens per minute: the prompt and `max_tokens` before the call, the real number after it |
| `concurrent` | calls at the same time; use `1` for a model on a small computer |

Limits differ per account and change often, so check yours: Groq at `console.groq.com/settings/limits`, Google at
`aistudio.google.com/rate-limit`. Without `limits`, the gateway still reacts to the provider's 429 answers.

Entries with the same provider, model and key share one count. Two keys of the same account usually share a limit at
the provider too, and creating extra accounts to get around limits breaks most providers' terms.

## A good chain

```yaml
fallbacks:
  groq-chat: [gemini-flash, groq-fast, local]
router:
  max_wait: 10
```

Put the local model last: it is the slowest, but it has no quota. Don't let a real model fall back to a mock one, or
users will get fake answers.

## Cache

```yaml
cache:
  enabled: true
  ttl_seconds: 3600
  max_entries: 1000
```

Only an identical request (same model, messages and settings, from the same API key) gets the stored answer. Answers are
kept in memory only, never shared between keys, and dropped on restart. Cut-off answers, answers from a fallback and
requests with tools are not stored. Send `x-gateway-cache: off` when you want a new answer each time.

## Costs on a free tier

You pay nothing, but the dashboard shows what the calls **would have cost** at list prices. That keeps budgets and
savings meaningful. For real spend, set both prices of a model to `0`.

## Privacy

Free tiers often allow the provider to use your data to improve its products. Check the terms, and send private data
only to a local model or a paid tier.

## Test your setup

```bash
uv run python scripts/quota_check.py --model groq-chat           # with fallbacks
uv run python scripts/quota_check.py --model groq-chat --alone   # one model on its own
```

Result on free Groq and Gemini keys, 26 December 2026, the same 96 generated questions at 18 per minute:

| | Answered | Failed |
|---|---|---|
| `gpt-oss-120b` on its own, before this feature | 53 | 43, all on the 10-per-minute limit |
| Fallback chain with quota awareness | 96 | 0 |

In the second run Gemini answered 68, `gpt-oss-120b` 15 and `gpt-oss-20b` 13, all correctly. Three calls were spent on
rate-limit errors: one on Groq's daily limit, mostly used up earlier that day, and two on Gemini's limit, which was not yet
in the config. Ollama was left out.

This is one run each. Most of the gain comes from having a second provider to switch to; quota awareness keeps the calls
from being wasted. The first run used low reasoning effort and the second the default.
