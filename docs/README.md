# Documentation

Start here. Read the guides in order the first time; later, jump to the one you need.

| # | Guide | Read it when you want to know… |
|---|---|---|
| 1 | [Overview and key terms](01-overview.md) | what an LLM gateway is, why teams use one, who would use this project, and what every term (deployment, fallback, cooldown, token, virtual key…) means |
| 2 | [How it works](02-how-it-works.md) | what happens between a client sending a request and getting an answer: auth, routing, retries, fallbacks, streaming, cost, logging |
| 3 | [Codebase guide](03-codebase-guide.md) | what every folder and file is for |
| 4 | [Setup and commands](04-setup-and-commands.md) | how to install, run, test and troubleshoot: every command, plus what `uv`, `uv.lock` and the venv are |
| 5 | [Configuration and providers](05-configuration-and-providers.md) | every `.env` setting, every `config.yaml` field, and exactly what to write to use Groq, OpenAI, Claude, Gemini, OpenRouter, Ollama or your own server |
| 6 | [API reference](06-api-reference.md) | every endpoint, its request and response, and every error code |
| 7 | [Docker and deployment](07-deployment.md) | how to run it in a container and put it online |
| 8 | [Savings optimizer](08-savings-optimizer.md) | how the gateway moves traffic to a cheaper model only where quality is proven |
| 9 | [Free tiers and local models](09-free-tiers.md) | how to run on free API keys and Ollama: limits, waiting, caching |
| 10 | [Live demo](10-live-demo.md) | what happens when a model dies, a limit is reached or two teams ask the same thing |
| 11 | [Technical guide](11-technical-guide.md) | the whole project end to end: a simple story, diagrams, and what every function does |

New here? The [feature list](features.md) shows everything the gateway does on one page.

The short version of the project:

> Your apps send OpenAI-style requests to **one** URL. The gateway decides which provider answers
> (Groq, OpenAI, Anthropic, Gemini, a local model…), **retries** and **falls back** to another model when one fails,
> and records the **tokens and dollar cost** of every request.
> Each team gets its own **API key with a budget**, and a **dashboard** shows where the money goes.
