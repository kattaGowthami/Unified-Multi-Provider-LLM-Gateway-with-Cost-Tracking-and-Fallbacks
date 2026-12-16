# 1. Overview and key terms

You don't need any background in LLM infrastructure to work on this project. This page gives you what you need.

## The problem

A company that uses large language models (LLMs) usually ends up with more than one provider:

```
  Search app ─────► OpenAI      (its own SDK, its own key, its own error format)
  Support bot ────► Anthropic   (a different SDK, a different request format)
  Data team ──────► Groq        (yet another key)
  Prototype ──────► Gemini
```

This causes real problems:

1. **Every app has to know every provider.** Changing from one model to another means changing code.
2. **When a provider has an outage or rate-limits you, the app just fails.**
3. **Nobody knows what anything costs.** The bill arrives at the end of the month with no breakdown by team.
4. **API keys are everywhere**, copied into every app.

## The solution: a gateway

A gateway is a single service that sits between your apps and the providers:

```
  Search app ──┐                        ┌──► OpenAI
  Support bot ─┼──►  LLM Gateway  ──────┼──► Anthropic
  Data team ───┤   one URL, one format  ├──► Groq
  Prototype ───┘   keys · retries ·     ├──► Gemini
                   fallbacks · costs    └──► local model (Ollama)
```

- Apps talk to **one URL in one format** (OpenAI's, because almost every tool already supports it).
- The real provider keys live **only in the gateway**. Apps get gateway keys, which you can limit and revoke.
- If a provider fails, the gateway **retries or switches to another model** without the app noticing.
- Every request is **logged with its cost**, so you can see spend by team, by model and by day.

This is what [LiteLLM](https://github.com/BerriAI/litellm)'s proxy does. This project rebuilds the core of it in a small
codebase that is easy to read and change.

## Who would use this?

| Person | What they care about | What the gateway gives them |
|---|---|---|
| **App developer** | Calling a model without caring which provider | One OpenAI-compatible URL; model names like `groq-chat` instead of provider details |
| **Platform / ML engineer** | Uptime, swapping models, keeping keys safe | Fallback chains, retries, cooldowns, load balancing; provider keys in one place |
| **Team lead** | Not overspending | A key per team with a budget; the request is refused when the budget runs out |
| **Finance / management** | Where the money goes | Dashboard: spend by model, provider, key and day |

## Key terms

| Term | Meaning in this project |
|---|---|
| **LLM** | Large language model: the AI model that writes the text (GPT-4o, Claude, Gemini, Llama…). |
| **Provider** | The company or server that runs the model and sells access to it: OpenAI, Anthropic, Google, Groq, or your own Ollama. |
| **Model name** | The name a client sends in `"model"`, chosen by you in `config.yaml` (for example `groq-chat`). It is an alias. |
| **Provider model** | The provider's own id for the model (for example `openai/gpt-oss-120b` on Groq). |
| **Deployment** | One entry in `config.yaml`: a model name + a provider + a provider model + an API key. Several deployments can share one model name. |
| **Token** | The unit models read and write, about ¾ of an English word. Providers charge per token. |
| **Prompt / input tokens** | Tokens you send (system prompt + conversation). |
| **Completion / output tokens** | Tokens the model writes back. Usually more expensive than input tokens. |
| **Price per 1M tokens** | How providers quote prices: for example $0.15 per million input tokens. |
| **Retry** | Sending the same request to the same deployment again after a temporary error. |
| **Retryable error** | An error that may go away by itself: rate limit (429), server error (5xx), timeout. Bad requests (400) and missing keys are *not* retryable. |
| **Fallback** | Switching to a *different model* after every deployment of the requested model failed. |
| **Fallback chain** | The ordered list of models to try: `gpt-4o-mini: [claude-sonnet, gemini-flash]`. |
| **Cooldown** | After a retryable failure, a deployment is tried last for a while (30 s by default), so other requests don't wait on it. |
| **Load balancing** | Spreading requests across deployments that share a model name, by `weight`. |
| **Master key** | The admin key (`GATEWAY_MASTER_KEY`). It can do everything, including use the dashboard. |
| **Virtual key** | A `sk-gw-…` key you create for an app or team. It can call models but not the admin API. |
| **Budget** | A spending limit in USD on a virtual key. |
| **Streaming / SSE** | Getting the answer word by word as it is generated. SSE (Server-Sent Events) is the HTTP format used for it. |
| **Mock provider** | A fake provider built into the gateway. It answers instantly with no key and no network, for demos and tests. |

## What's in the box

| Part | Technology | Job |
|---|---|---|
| Backend | Python 3.12, FastAPI, httpx, SQLite | The gateway itself: API, routing, providers, costs, keys |
| Frontend | React 19, Vite | The dashboard: charts, logs, keys, playground |
| Config | `config.yaml` + `.env` | Which models exist and how to reach them |
| Tooling | uv, pytest, ruff, npm, GitHub Actions, Docker | Install, test, lint, build, deploy |

Next: [how a request flows through the gateway](02-how-it-works.md).
