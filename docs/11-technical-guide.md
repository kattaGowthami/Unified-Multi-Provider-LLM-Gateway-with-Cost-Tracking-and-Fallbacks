# 11. Technical guide: the whole project, end to end

This guide starts with a simple story, then shows how to run the project, how it is built, where to start reading the
code, and what every function does.

## 1. The simple story

Imagine a school with many **teachers**. Each teacher is an AI model. Some are brilliant and expensive. Some are quick
and cheap. Each one speaks a different language.

Students (your **apps**) have questions. Without help, every student must find a teacher, learn that teacher's language,
and hope the teacher isn't ill today.

So the school hires a **receptionist**. That is this gateway.

| In the story | In the project |
|---|---|
| Students bring every question to one desk | One API for all AI models |
| The receptionist checks the student's card | API keys for each team |
| Each class has pocket money for questions | Budgets and rate limits |
| "I just answered that one!" | The cache |
| She translates the question for the teacher | Provider adapters |
| A teacher is ill, so she asks the next one | Fallbacks |
| "This teacher takes only 10 questions a minute" | Quota tracking |
| She writes every question and its price in a notebook | Logs and cost tracking |

She also has a **clever trick to save money**. Sometimes she quietly gives the same question to a cheap teacher too, and
an examiner compares the two answers. If the cheap teacher keeps doing well at spelling, spelling questions go to the
cheap teacher, first a few and then all. If the cheap teacher is bad at maths, maths stays with the expert. If the cheap
teacher gets worse later, the questions go back.

That trick is the **savings optimizer**, and it is what makes this project different.

## 2. Run it on your computer

You need [Git](https://git-scm.com), [uv](https://docs.astral.sh/uv/) (it installs Python for you) and
[Node.js](https://nodejs.org) 20.19 or newer. On Windows, use WSL. **No AI keys are needed** for the demo.

**Step 1. Get the code and install it** (once)

```bash
git clone https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks.git
cd Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks

cd backend
uv sync
cp .env.example .env

cd ../frontend
npm ci
npm run build
```

**Step 2. Start it**

```bash
cd ../backend
uv run gateway
```

**Step 3. Open it.** Go to <http://localhost:8000> and sign in with `sk-master-change-me`. Click **Live demo**, then
**Run all six**.

**Step 4. Fill the Savings page** (optional, in a second terminal, from the `backend` folder)

```bash
uv run python scripts/demo_savings.py
```

Stop the gateway with `Ctrl+C`.

| I want to… | Do this |
|---|---|
| use real AI models | put your keys in `backend/.env`, for example `GROQ_API_KEY=...`, and restart |
| use another port | `GATEWAY_PORT=8010 uv run gateway` |
| change the password | edit `GATEWAY_MASTER_KEY` in `backend/.env` and restart |
| run the tests | `uv run pytest` in `backend` |
| work on the dashboard with live reload | `npm run dev` in `frontend`, then open <http://localhost:5173> |
| use Docker instead | `docker compose up --build` in the main folder |
| see every API endpoint | open <http://localhost:8000/docs> |

Never put real keys in `.env.example`: that file goes to GitHub, `.env` does not.

## 3. Architecture

```mermaid
flowchart TB
    subgraph Users
        APPS["Apps and agents"]
        UI["Dashboard<br/>(React)"]
    end
    subgraph GW["Gateway (Python, FastAPI)"]
        direction TB
        AUTH["Auth<br/>keys, budgets, limits"] --> CACHE["Cache"]
        CACHE --> OPT["Savings optimizer<br/>premium or cheap?"]
        OPT --> ROUTER["Router<br/>retries, fallbacks, quotas"]
        ROUTER --> ADAPT["Provider adapters<br/>translate the format"]
    end
    subgraph AI["AI models"]
        CLOUD["Cloud: Groq, Gemini,<br/>OpenAI, Claude…"]
        LOCAL["Your computer: Ollama"]
        MOCK["Pretend models<br/>for demos and tests"]
    end
    DB[("SQLite<br/>keys, logs, costs,<br/>test results")]
    APPS -->|"/v1"| AUTH
    UI -->|"/api"| AUTH
    ADAPT --> CLOUD
    ADAPT --> LOCAL
    ADAPT --> MOCK
    GW --> DB
```

| Part | Built with | Why |
|---|---|---|
| Backend | Python 3.12, FastAPI, httpx | handles many slow AI calls at the same time |
| Storage | SQLite | one file, nothing to install |
| Dashboard | React, Vite | charts drawn by hand, no chart library |
| Packaging | Docker, GitHub Actions | tested on every push |

## 4. The journey of one request

```mermaid
sequenceDiagram
    autonumber
    participant A as App
    participant R as openai_routes.py
    participant G as auth.py
    participant C as cache.py
    participant O as optimizer
    participant T as router.py
    participant P as AI model
    participant D as database.py
    A->>R: question + team key
    R->>G: who is this? any budget left?
    G-->>R: Support team, ok
    R->>C: seen this before?
    alt yes
        C-->>R: stored answer
        R->>D: log it (cost $0)
        R-->>A: answer
    else no
        R->>O: premium or cheap model?
        O-->>R: models to try, in order
        R->>T: get an answer
        T->>P: ask
        P-->>T: answer
        T-->>R: answer + which model
        R->>D: save tokens and cost
        R-->>A: answer
        R--)O: maybe test the other model too
    end
```

The last step runs in the background, so the user never waits for it.

## 5. What happens when a model fails

```mermaid
flowchart TD
    S(["Need an answer"]) --> N{"Another model<br/>to try?"}
    N -- yes --> L{"Is it at<br/>its limit?"}
    L -- "yes: skip it, no call" --> N
    L -- no --> CALL["Ask the model"]
    CALL --> OK{"Usable<br/>answer?"}
    OK -- yes --> DONE(["Send the answer"])
    OK -- "no: error, timeout,<br/>nonsense or empty" --> RETRY{"Worth<br/>retrying?"}
    RETRY -- "yes, once" --> CALL
    RETRY -- no --> COOL["Let a broken model<br/>rest for 30 seconds"]
    COOL --> N
    N -- no --> W{"Will a limited model<br/>be free soon?"}
    W -- "yes: wait up to 10 s" --> L
    W -- no --> ERR(["Clear error with<br/>what was tried"])
```

A team's request never falls back to a model that the team may not use.

If a streamed answer breaks **after** some text has reached the user, the gateway can't take it back. The stream then ends
with an error.

## 6. How the savings optimizer works

```mermaid
flowchart TD
    Q["Request"] --> K["Find the task type<br/>maths, summary, code…"]
    K --> M{"Has this type<br/>moved to cheap?"}
    M -- "not yet" --> PR["Premium answers"]
    M -- "yes" --> CH["Cheap answers"]
    PR --> U(["User"])
    CH --> U
    U -.->|"a sample, in<br/>the background"| B["Ask the other<br/>model too"]
    B --> J["Compare: free checks<br/>first, then a judge"]
    J --> E{"Enough<br/>proof?"}
```

Each task type climbs these steps by itself:

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Testing
    Testing: 0%, testing only
    Small: 5% of traffic
    Medium: 25% of traffic
    Full: 100%, still checking
    Back: Back to premium
    Testing --> Small: proven
    Small --> Medium: proven
    Medium --> Full: proven
    Testing --> Back: too low or unclear
    Small --> Back: too low or unclear
    Medium --> Back: too low or unclear
    Full --> Back: quality drops
    Back --> Testing: admin clicks Test again
```

**What "proven" means.** If the cheap model does well in 23 of 25 tests, that may be luck. So the gateway asks: what is
the *lowest* true success rate that still fits these results? It moves up only when that lowest value reaches the target
(90% by default). With perfect results, that takes 50 tests per step. The formulas are in
[guide 8](08-savings-optimizer.md#the-statistics).

## 7. What is saved in the database

```mermaid
erDiagram
    api_keys ||--o{ request_logs : "makes"
    opt_segments ||--o{ opt_pairs : "is judged by"
    opt_segments ||--o{ opt_events : "has history"
    opt_segments ||--o| opt_served : "counts"
    api_keys {
        text name
        text key_hash "never the real key"
        real max_budget
        real spend
        int rpm
        int rpd
        text default_model
    }
    request_logs {
        text model_requested
        text model_used
        int tokens
        real cost
        int latency_ms
        text status
    }
    opt_segments {
        text experiment
        text segment "task type"
        int stage
        text status
    }
    opt_pairs {
        text verdict "better, tie or worse"
        real baseline_cost
        real candidate_cost
        text human_verdict
    }
    opt_events {
        text action
        text reason
    }
    opt_served {
        int requests
        real cost
    }
```

One more table, `quota_calls`, remembers when each limited model was called in the last 24 hours. (`tokens` above stands
for two columns, prompt and completion.)

## 8. Where to start reading the code

Read in this order. Follow one request and ignore the rest at first.

| Step | Open | Look for | You will learn |
|---|---|---|---|
| 1 | `backend/config.yaml` | `models`, `fallbacks` | what can be configured |
| 2 | `main.py` | `create_app` | how the parts are put together |
| 3 | `api/openai_routes.py` | `chat_completions` | **the whole journey, in one function** |
| 4 | `auth.py` | `get_caller` | how a team is recognised |
| 5 | `router.py` | `complete`, `_route`, `_try` | how fallbacks work |
| 6 | `limits.py` | `Limits.check` | how quotas are counted |
| 7 | `providers/openai_compat.py` | `chat` | how a real model is called |
| 8 | `optimizer/engine.py` | `assign`, `observe`, `_evaluate` | how money is saved |
| 9 | `optimizer/stats.py` | `decide` | how proof is measured |

How the files use each other:

```mermaid
flowchart TD
    main["main.py"] --> routes["api/openai_routes.py"]
    main --> admin["api/admin_routes.py"]
    routes --> auth["auth.py"]
    admin --> auth
    routes --> cache["cache.py"]
    routes --> engine["optimizer/engine.py"]
    routes --> router["router.py"]
    routes --> pricing["pricing.py"]
    engine --> router
    engine --> quality["optimizer/quality.py"]
    engine --> stats["optimizer/stats.py"]
    engine --> store["optimizer/store.py"]
    router --> limits["limits.py"]
    router --> prov["providers/*"]
    auth --> db["database.py"]
    routes --> db
    limits --> db
    store --> db
```

## 9. Every function explained

All 215 backend functions, file by file. *"X, inside Y"* means a small helper defined within Y.

### [`main.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/main.py)

The front door. Builds the app and starts the server.

| Function | What it does |
|---|---|
| `create_app` | Loads the settings and config, opens the database, creates the router, optimizer, cache and key limits, and plugs in the web routes. Everything is stored in one Gateway object. |
| `lifespan`, inside `create_app` | Runs at start and stop. Opens the shared HTTP client, starts the hourly clean-up, and closes everything neatly at the end. |
| `http_error`, inside `create_app` | Turns errors into the shape OpenAI uses, so any OpenAI library can show them properly. |
| `run` | What `uv run gateway` calls. Starts the web server on the chosen port. |

### [`settings.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/settings.py)

Reads .env: master key, port, file locations.

| Function | What it does |
|---|---|
| `_env_path` | Reads a file path from an environment variable, or uses the default. |

### [`config.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/config.py)

Reads config.yaml and refuses mistakes early.

| Function | What it does |
|---|---|
| `resolve_secret` | Turns `env:GROQ_API_KEY` into the real key, so keys never sit in config.yaml. |
| `Deployment.id` | A unique name for one configured model: name, provider and model. |
| `Deployment.label` | A short name for people, such as `groq/openai/gpt-oss-120b`. |
| `Experiment.__post_init__` | Checks the experiment's numbers, for example that shares are between 0 and 1. |
| `check`, inside `__post_init__` | Raises a readable error if one rule is broken. |
| `GatewayConfig.model_names` | All model names, without repeats. |
| `GatewayConfig.deployments_for` | All deployments that share one name (used for load balancing). |
| `load_config` | Opens the YAML file and passes it to parse_config. |
| `parse_config` | Turns the YAML into Python objects and checks every part. |
| `_check_embeddings` | Makes sure an embedding model can never fall back to a different one, because their vectors can't be mixed. |
| `_parse_experiments` | Reads the savings experiments and checks that their models exist. |

### [`auth.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/auth.py)

The guard at the door: who are you, and may you come in?

| Function | What it does |
|---|---|
| `Caller.can_use` | Is this model on the key's allowed list? |
| `_token` | Finds the key in the request headers. |
| `get_caller` | Checks the key: master key, valid team key, revoked, or out of budget. Returns a Caller. |
| `require_admin` | Lets only the master key through. Protects the dashboard API. |

### [`schemas.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/schemas.py)

The shapes of the data that moves through the gateway.

| Function | What it does |
|---|---|
| `message_text` | Flattens a message to plain text. |
| `estimate_tokens` | A rough token count: about 4 characters per token. |
| `Usage.total_tokens` | Prompt tokens plus answer tokens. |
| `fill_usage` | Estimates the tokens if the provider didn't report them, so cost is never missing. |
| `EmbeddingRequest.texts` | The input as a list, even if one text was sent. |
| `EmbeddingRequest.stream` | Always False; lets the logging code treat both request types alike. |

### [`api/openai_routes.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/api/openai_routes.py)

The main road. Every AI request comes through here.

| Function | What it does |
|---|---|
| `chat_completions` | **The most important function.** Runs the whole journey: check the key, look in the cache, ask the optimizer, call the router, save the cost, send the answer. |
| `sse`, inside `chat_completions` | Formats one piece of a streamed answer. |
| `chunk`, inside `chat_completions` | Builds one OpenAI-style stream piece. |
| `events`, inside `chat_completions` | Sends the streamed answer piece by piece, then logs it when it ends. |
| `_admit` | May this key use this model, is the model the right kind, and is the team within its rate limit? |
| `_record` | Writes the request to the log, works out the cost and charges the team's key. |
| `_cached_response` | Answers from memory, for free, streamed or not. |
| `_was_tried` | Did the cheap model really fail, or was it only at its limit? Only a real failure counts against it. |
| `_failed` | Builds the error reply when no model could answer, with the time to try again. |
| `_gateway_headers` | Adds headers that say which model answered and what it cost. |
| `_error_body` | The standard error shape. |
| `list_models` | Lists the models this key may use. |
| `embeddings` | Turns texts into vectors, for search and RAG. |
| `encode`, inside `embeddings` | Sends each vector as numbers or as compact base64, whichever was asked for. |

### [`api/admin_routes.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/api/admin_routes.py)

The dashboard's back office. Needs the master key, except health.

| Function | What it does |
|---|---|
| `health` | Says the server is alive. |
| `me` | Lets the login page check the master key. |
| `stats` | Totals and charts for the dashboard. |
| `logs` | The list of past requests. |
| `models` | Every model with its price, quota used and status. |
| `simulate_outage` | Switches a model off on purpose, to test the fallbacks. |
| `reload_config` | Reads config.yaml again without a restart, and empties the cache. |
| `optimizer` | All the data for the Savings page. |
| `optimizer_action` | The Promote, Roll back and Test again buttons. |
| `_candidate_side` | Decides whether the cheap answer is shown as A or B, so reviewers can't guess. |
| `next_review` | Gives a person one pair of answers to compare, without saying who wrote which. |
| `submit_review` | Saves the person's choice and shows what the judge had said. |
| `list_keys` | All team keys (never the full key). |
| `create_key` | Makes a team key with its budget, limits and default model. The full key is shown once. |
| `set_key_limits` | Changes a key's requests per minute and per day. |
| `revoke_key` | Switches a key off at once. |

### [`router.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/router.py)

The traffic police. Picks a model, retries, and falls back.

| Function | What it does |
|---|---|
| `Router.complete` | Gets one full answer from the best available model. |
| `call`, inside `complete` | Calls one provider, books the tokens used, and rejects empty answers. |
| `Router.stream` | The same for streamed answers. It commits to a model only when real text arrives. |
| `call`, inside `stream` | Starts one stream and waits for its first real piece. |
| `Router.embed` | The same for embeddings, but only with copies of the same model. |
| `call`, inside `embed` | Calls one embedding provider and checks that every text got a vector. |
| `Router._route` | **The heart of the fallbacks.** Goes through the candidates until one answers. If all are at their limit, it waits a little. If all fail, it raises an error. |
| `note`, inside `_route` | Writes down each step. The Live demo page draws these. |
| `Router._try` | Tries one model: checks its limit, calls it, retries if that makes sense, and treats anything unusable as a failure. |
| `Router._candidates` | The list of models to try, in order. Leaves out models the team may not use and puts recently failed ones last. |
| `Router.plan` | The model asked for, followed by its fallbacks from config.yaml. |
| `Router._order` | Shuffles copies of the same model by weight, to share the load. |
| `Router._cool_down` | Marks a model as recently failed, for 30 seconds. |
| `Router.is_cooling_down` | Is this model still resting? |
| `Router.simulate_outage` | Makes a model fail on purpose, or brings it back. |
| `Router._timeout` | How long to wait for this model. |
| `Router._tokens` | Estimates how many tokens a request will need, for the token limit. |
| `Router._tracked` | Watches a stream and frees its place when it ends. |
| `Router.__init__` | Remembers the config, the HTTP client and the limits. |
| `AllDeploymentsFailedError.__init__` | Collects everything that went wrong into one clear message. |
| `_prepend` | Puts the first pieces of a stream back in front of the rest. |
| `_is_empty` | Did the model finish without saying anything? |

### [`limits.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/limits.py)

The counter. Knows how much of each free quota is used.

| Function | What it does |
|---|---|
| `Limits.check` | May we call this model now? If not, says why and how long to wait. |
| `cap`, inside `check` | The limit to apply. Background tests get only half of it. |
| `Limits.start` | Counts a call that begins. |
| `Limits.finish` | Books the real token count and frees the place. |
| `Limits.block` | Leaves a model alone for as long as the provider asked. |
| `Limits.usage` | The numbers behind the quota bars on the Models page. |
| `Limits._id` | One counter per provider account, even if several names use it. |
| `Limits._quota` | Gets the counter and drops calls older than a day. |
| `Limits.__init__` | Loads the last 24 hours from the database, so a restart doesn't reset the count. |
| `KeyLimits.admit` | Counts a team's request, or says it must wait. |
| `KeyLimits.__init__` | Prepares the per-team counters. |

### [`cache.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/cache.py)

The memory. Remembers answers to repeated questions.

| Function | What it does |
|---|---|
| `Cache.key` | Makes a fingerprint of the request and the team. Different teams never share an answer. |
| `Cache.get` | Finds a stored answer that hasn't expired. |
| `Cache.put` | Stores a complete answer, and drops the oldest when full. |
| `Cache.clear` | Forgets everything. |
| `Cache.__init__` | Starts with an empty memory. |

### [`pricing.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/pricing.py)

The price list.

| Function | What it does |
|---|---|
| `get_price` | The price of a model: from config.yaml, or from the built-in list. |
| `compute_cost` | Tokens × price = cost. |

### [`database.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/database.py)

The notebook. Saves keys and requests in one SQLite file.

| Function | What it does |
|---|---|
| `Database.__init__` | Opens the file, creates the tables, and upgrades older databases. |
| `Database._query` | Reads rows, one thread at a time. |
| `Database._execute` | Writes a change and saves it. |
| `Database.close` | Closes the file. |
| `Database._key_row` | Cleans up a key's row and removes its hash before it is shown. |
| `Database.create_key` | Makes a random key and stores only its hash. |
| `Database.get_key` | Finds a key by number. |
| `Database.find_key` | Finds a key by its secret, using the hash. |
| `Database.list_keys` | All keys, newest first. |
| `Database.revoke_key` | Marks a key as switched off. |
| `Database.set_key_limits` | Saves new limits for a key. |
| `Database.recent_request_times` | When a key was used in the last day; restores its count after a restart. |
| `Database.add_spend` | Adds a cost to a key's total. |
| `Database.log_request` | Saves one request. |
| `Database.list_logs` | Reads requests for the Logs page, with filters. |
| `Database.stats` | Adds everything up for the dashboard. |
| `hash_key` | Scrambles a key one way (SHA-256), so a stolen database holds no working keys. |
| `now_iso` | The current time as text. |

### [`providers/base.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/providers/base.py)

The rules that every provider translator follows.

| Function | What it does |
|---|---|
| `Provider.chat` | To be filled in by each provider: get one answer. |
| `Provider.stream` | To be filled in by each provider: get an answer piece by piece. |
| `Provider.embed` | Says embeddings aren't supported, unless a provider fills it in. |
| `Provider.check_key` | Fails at once if the API key is missing. |
| `ProviderError.__init__` | An error that also knows if retrying makes sense and how long to wait. |
| `post_json` | Sends a request and turns every kind of failure into a ProviderError. |
| `stream_sse` | Reads a streamed reply line by line, and spots errors hidden inside it. |
| `parse_retry_after` | Understands "try again in 6s" in the styles of Groq, OpenAI and Gemini. |
| `_error_message` | Finds the readable message in an error reply. |
| `_http_error` | Builds a ProviderError from a failed reply. |

### [`providers/__init__.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/providers/__init__.py)

The phone book of providers.

| Function | What it does |
|---|---|
| `get_provider` | Finds the translator for a provider name. |

### [`providers/openai_compat.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/providers/openai_compat.py)

Talks to Groq, OpenAI, Ollama, OpenRouter and others that copy OpenAI's format.

| Function | What it does |
|---|---|
| `OpenAICompatProvider.chat` | Gets one answer. |
| `OpenAICompatProvider.stream` | Gets a streamed answer. |
| `OpenAICompatProvider.embed` | Gets vectors. |
| `OpenAICompatProvider._url` | The provider's web address. |
| `OpenAICompatProvider._headers` | Adds the API key. |
| `OpenAICompatProvider._body` | Builds the request and removes data meant only for Gemini. |
| `OpenAICompatProvider.__init__` | Remembers the provider's name and whether it needs a key. |
| `_usage` | Reads the token counts. |

### [`providers/anthropic.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/providers/anthropic.py)

Translates to and from Claude's format.

| Function | What it does |
|---|---|
| `AnthropicProvider.chat` | Gets one answer from Claude. |
| `AnthropicProvider.stream` | Gets a streamed answer, tool calls included. |
| `AnthropicProvider._body` | Rewrites the messages, tools and settings in Claude's style. |
| `AnthropicProvider._url` | Claude's web address. |
| `AnthropicProvider._headers` | Claude's key and version headers. |

### [`providers/gemini.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/providers/gemini.py)

Translates to and from Google Gemini's format.

| Function | What it does |
|---|---|
| `GeminiProvider.chat` | Gets one answer from Gemini. |
| `GeminiProvider.stream` | Gets a streamed answer. |
| `GeminiProvider.embed` | Gets vectors. |
| `GeminiProvider._body` | Rewrites the messages, tools and JSON settings in Gemini's style. |
| `GeminiProvider._url` | Gemini's web address. |
| `GeminiProvider._headers` | Adds the API key. |
| `_parse` | Pulls the text, tool calls and finish reason out of a reply. |
| `_model_parts` | Rewrites earlier tool calls, with the signature Gemini wants back. |
| `_usage` | Reads the token counts, including "thinking" tokens, which are billed too. |

### [`providers/tools.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/providers/tools.py)

Shared helpers for tool calling.

| Function | What it does |
|---|---|
| `functions` | The tools listed in a request. |
| `tool_choice` | Must the model use a tool, may it, or must it not? |
| `calls` | The tool calls in an earlier message. |
| `arguments` | Reads a tool call's arguments as a dictionary. |
| `make_call` | Builds a tool call in OpenAI's shape. |
| `require_text` | Refuses images where they would be lost, so another model can be tried. |

### [`providers/mock.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/providers/mock.py)

A pretend AI for demos and tests. No key, no internet.

| Function | What it does |
|---|---|
| `MockProvider.chat` | Gives a pretend answer. |
| `MockProvider.stream` | Gives it word by word. |
| `MockProvider.embed` | Makes repeatable pretend vectors. |
| `MockProvider._prepare` | Waits, fails or answers wrongly, as set in config.yaml. |
| `_wrong_rate` | How often to be wrong for this kind of question. |
| `_tool_call` | Pretends to call a tool. |
| `_judge` | Pretends to be the judge. |

### [`optimizer/engine.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/optimizer/engine.py)

The money saver. Tests cheap models and moves traffic carefully.

| Function | What it does |
|---|---|
| `Optimizer.assign` | **Before the call:** finds the task type and picks premium or cheap. |
| `Optimizer.observe` | **After the call:** counts the saving and starts a background test for some requests. |
| `Optimizer._compare` | Runs one test in the background. A mistake here can never break the gateway. |
| `Optimizer._compare_inner` | Asks the other model, has both answers scored, and records the result. |
| `ask_judge`, inside `_compare_inner` | Asks the judge model and adds up what it costs. |
| `Optimizer._call` | One background call to one model, logged so its cost is visible. |
| `Optimizer._record` | Saves the comparison, then checks if it's time to decide. |
| `Optimizer._evaluate` | **The decision:** move up, roll back, or keep testing. |
| `Optimizer._pass` | The cheap model proved itself: go to the next step, or ask an admin. |
| `Optimizer._advance` | Moves up one step (5% → 25% → 100%). |
| `Optimizer._stop` | Sends all traffic back to the premium model. |
| `Optimizer.manual` | Carries out the admin's buttons. |
| `Optimizer._share` | The share of traffic on the cheap model right now. |
| `Optimizer._bucket` | Gives each conversation a fixed number, so it stays on one model. |
| `Optimizer._fingerprint` | Notices when models or rules change, because old proof is then worthless. |
| `Optimizer.reload` | Restarts testing where the models or rules changed. |
| `Optimizer.experiments` | The experiments in config.yaml. |
| `Optimizer.report` | Everything the Savings page shows. |
| `Optimizer._segment_report` | The numbers for one task type, including the money saved. |
| `Optimizer.purge` | Deletes stored text that is too old. |
| `Optimizer.housekeeping` | Runs that clean-up every hour. |
| `Optimizer.drain` | Waits for running tests to finish (used by the automatic tests). |
| `Optimizer.close` | Stops background work at shutdown. |
| `Optimizer.__init__` | Sets up the store and the queue for background tests. |
| `Assignment.model` | The model that was chosen. |
| `Assignment.public` | What the reply may say about the choice. |

### [`optimizer/quality.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/optimizer/quality.py)

The examiner. Compares two answers.

| Function | What it does |
|---|---|
| `classify` | Finds the task type (maths, code, summary…) from keywords, or from the app's own label. |
| `exact_check` | Free checks first: same text, same JSON, broken JSON, or empty. |
| `score` | Uses the free check, or asks the judge twice with the answers swapped, so position can't win. |
| `judge_prompt` | Writes the question for the judge. |
| `parse_verdict` | Reads A, B or TIE from the judge's reply. |
| `is_text_only` | Can this request be compared? Requests with tools or images can't. |
| `_wants_json` | Did the app ask for JSON? |
| `_parse_json` | Tries to read text as JSON. |

### [`optimizer/stats.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/optimizer/stats.py)

The maths. Is it proof, or just luck?

| Function | What it does |
|---|---|
| `decide` | Promote, roll back or continue, based on the bounds below. |
| `lower_bound` | The lowest true pass rate that still fits the results. |
| `upper_bound` | The highest true pass rate that still fits the results. |
| `alpha_for_look` | Makes each extra look stricter, because checking often gives luck more chances. |
| `_cdf` | The binomial formula behind the bounds. |

### [`optimizer/store.py`](https://github.com/kattaGowthami/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks/blob/main/backend/src/gateway/optimizer/store.py)

The optimizer's own notebook.

| Function | What it does |
|---|---|
| `Store.segment` | The progress of one task type. |
| `Store.segments` | The progress of all task types. |
| `Store.add_segment` | Starts tracking a new task type. |
| `Store.move` | Saves a new stage and starts a fresh round of proof. |
| `Store.add_pair` | Saves one comparison. |
| `Store.round_totals` | Counts passes and fails in this round. |
| `Store.lifetime` | All-time costs and speeds, for the savings. |
| `Store.add_served` | Counts an answer given by the cheap model. |
| `Store.add_event` | Writes a decision to the history. |
| `Store.events` | Reads that history. |
| `Store.next_review` | Picks a random comparison for a person to check. |
| `Store.pair` | Finds one comparison. |
| `Store.set_human_verdict` | Saves the person's opinion. |
| `Store.judge_agreement` | How often people and the judge agree. |
| `Store.purge_text` | Deletes old prompts and answers. |
| `Store.__init__` | Creates the tables. |

### The dashboard (`frontend/`)

| File | What it does |
|---|---|
| `src/main.jsx` | Puts the app on the page. |
| `src/App.jsx` | `App` checks the login, draws the menu and shows the chosen page. `useTheme` handles light and dark. |
| `src/api.js` | Talks to the backend. `api` makes any call, `chat` and `streamChat` send messages, `getKey`/`setKey`/`clearKey` remember the login, `headers` adds the key, `readError` finds the error text, `fmtCost`/`fmtInt`/`fmtTime` format numbers. |
| `src/pages/Login.jsx` | `Login` asks for the master key. |
| `src/pages/Dashboard.jsx` | `Dashboard` shows spend and charts, refreshed every 10 seconds. |
| `src/pages/Demo.jsx` | `Demo` runs the six cases with real requests. `ask` sends one request as a team, `askUntil` repeats until a limit is hit, `outage` switches a model off, `steps` tidies the path and `Path` draws it. |
| `src/pages/Savings.jsx` | `Savings` shows the optimizer. `Evidence` draws the proof bar, `Review` lets a person check the judge, `status` picks the label, `pct` and `money` format numbers. |
| `src/pages/Playground.jsx` | `Playground` is a chat window for any model. |
| `src/pages/Logs.jsx` | `Logs` lists every request; click a row for details. |
| `src/pages/Keys.jsx` | `Keys` creates and revokes team keys. `number` turns an empty box into "no limit". |
| `src/pages/Models.jsx` | `Models` lists models. `Quota` draws the usage bars, `wait` and `price` format numbers. |
| `src/components/Charts.jsx` | `BarChart`, `ColumnChart` and `StatTile` draw the charts, `useTooltip` the hover box. |

## 10. How it is tested

`uv run pytest` runs 104 tests without internet or keys. They cover the broken-provider cases, the statistics, budgets and
limits, every adapter, and the optimizer's rollout and rollback. GitHub runs them on every push, and also builds and
starts the Docker image.

## 11. What it does not do yet

* It runs as **one** server with SQLite. That suits a team, not a large company.
* The savings rollout has been run only with **simulated** models, not real users.
* Savings tests compare text answers only, not requests with tools or images.
* Groq, Gemini and Ollama were tested live. The other providers were not.
