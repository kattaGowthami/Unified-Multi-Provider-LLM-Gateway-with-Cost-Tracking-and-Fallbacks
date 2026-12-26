# 4. Setup and commands

All commands are for the Ubuntu terminal in WSL (VS Code: *Terminal → New Terminal*). `REPO` means the project
folder: `~/gateway/Unified-Multi-Provider-LLM-Gateway-with-Cost-Tracking-and-Fallbacks`.

## Tools you need (and why)

| Tool | What it is | Why we need it |
|---|---|---|
| **uv** | Fast Python package and project manager | installs Python and the packages into the project's own environment, and runs commands in it |
| **Node.js 20.19+ and npm** | JavaScript runtime and package manager | runs the dashboard's dev server and builds it |
| **git** | Version control | saves the history of the code |
| **Docker** *(optional)* | Runs apps in containers | only for [guide 7](07-deployment.md) |
| **Provider API keys** *(optional)* | Keys from Groq, OpenAI, Anthropic, Google… | to call real models; the mock models work without any |

Install uv if you don't have it: `curl -LsSf https://astral.sh/uv/install.sh | sh`

### What are uv, `uv.lock` and `.venv`?

- **`pyproject.toml`** lists what the project needs (`fastapi`, `httpx`…) with minimum versions.
- **`uv.lock`** records the *exact* version of every package, including dependencies of dependencies. Everyone who
  runs `uv sync` gets identical packages. It is generated; commit it, never edit it by hand.
- **`.venv/`** is the project's private Python environment, created by `uv sync`. It is git-ignored.
- **`uv run <command>`** runs a command inside `.venv` without you having to "activate" anything.
- **`uv add <package>`** adds a dependency to `pyproject.toml` and `uv.lock` in one step (`uv add --dev` for tools
  only needed while developing, like pytest).

---

## First-time setup

Do these once, in order.

### 1. Backend

```bash
cd REPO/backend
uv sync                         # creates .venv and installs every Python package (incl. dev tools)
cp .env.example .env            # then edit .env: set GATEWAY_MASTER_KEY and any provider keys you have
```

### 2. Frontend

```bash
cd REPO/frontend
npm install                     # creates node_modules/ from package.json
```

### 3. (Optional) Add provider keys

Open `backend/.env` and fill in what you have, for example `GROQ_API_KEY=gsk_...`.
Models whose key is empty still appear, but calls to them fail fast and fall back. See [guide 5](05-configuration-and-providers.md).

---

## Starting the app (every day)

Use two terminals.

| Terminal | Commands | Then open |
|---|---|---|
| 1 – backend | `cd REPO/backend` then `uv run gateway` | http://localhost:8000/docs (interactive API docs) |
| 2 – frontend | `cd REPO/frontend` then `npm run dev` | **http://localhost:5173** (the dashboard) |

Sign in with the value of `GATEWAY_MASTER_KEY` from `backend/.env`.

- Run `npm` inside `frontend/`. From any other folder you'll get `ENOENT … package.json`.
- Changes to `.env` need a backend restart (`Ctrl+C`, then `uv run gateway` again).
- Changes to `config.yaml` don't: click **Reload config.yaml** on the Models page.

### Fill the dashboard with demo data

```bash
cd REPO/backend
uv run python scripts/demo_traffic.py                   # 30 requests to mock-chat / flaky-chat, no keys needed
uv run python scripts/demo_traffic.py 10 groq-chat      # 10 real Groq requests (needs GROQ_API_KEY)
```

### One server instead of two

```bash
cd REPO/frontend && npm run build        # writes frontend/dist
cd REPO/backend && uv run gateway        # now also serves the dashboard at http://localhost:8000
```

---

## Command reference

### Backend (`cd REPO/backend`)

| Command | What it does |
|---|---|
| `uv sync` | Install or update packages to match `uv.lock` |
| `uv run gateway` | Start the gateway on port 8000 |
| `GATEWAY_PORT=9000 uv run gateway` | Start it on another port |
| `uv run pytest` | Run all tests (offline, ~1 s) |
| `uv run pytest -k fallback -v` | Run only tests with "fallback" in the name, with details |
| `uv run ruff check src scripts tests` | Lint (find bugs and style problems) |
| `uv run ruff check --fix src scripts tests` | Lint and fix what can be fixed automatically |
| `uv add <package>` / `uv add --dev <package>` | Add a dependency / a dev-only tool |
| `uv run python scripts/demo_traffic.py [N] [models…]` | Send N sample requests |

### Frontend (`cd REPO/frontend`)

| Command | What it does |
|---|---|
| `npm install` | Install packages |
| `npm run dev` | Dev server on :5173 with instant reload |
| `npm run build` | Production build into `dist/` |
| `npm run lint` | Lint with oxlint |
| `npm run preview` | Serve the built `dist/` to check it |

### Docs (from `REPO`)

| Command | What it does |
|---|---|
| `uvx --with mkdocs-material mkdocs serve -a localhost:8001` | Preview the documentation website at http://localhost:8001 |
| `uvx --with mkdocs-material mkdocs build --strict` | Build it into `site/` (fails on broken links) |

### Quick checks with curl

```bash
KEY=sk-master-change-me     # your GATEWAY_MASTER_KEY

curl localhost:8000/api/health
curl localhost:8000/v1/models -H "Authorization: Bearer $KEY"
curl localhost:8000/v1/chat/completions -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model":"mock-chat","messages":[{"role":"user","content":"hi"}]}'
curl -N localhost:8000/v1/chat/completions -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model":"mock-chat","stream":true,"messages":[{"role":"user","content":"hi"}]}'
```

---

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Dashboard says "Invalid or revoked API key" | The key you typed isn't `GATEWAY_MASTER_KEY`. Check `backend/.env`, and restart the backend after changing it. |
| Dashboard says "That is a virtual key" | You signed in with an `sk-gw-…` key. The dashboard needs the master key. |
| Dashboard shows a network error / blank page | The backend isn't running, or not on port 8000. Start it with `uv run gateway`. |
| Every request to a real model ends up at `mock-chat` | The provider key is missing or wrong, so the gateway falls back. Open **Logs**, click the row and read the error. The **Models** page shows "✕ no API key". |
| `HTTP 401: Invalid API Key` in a log row | The provider rejected your key. Fix it in `backend/.env` and restart. |
| `HTTP 404 … model not found` in a log row | The `model:` in `config.yaml` isn't a valid id at that provider. Check the provider's model list. |
| `402 Budget exceeded` | That virtual key reached its `max_budget`. Create a new key or use the master key. |
| `404 Model 'x' is not configured` | The client asked for a name that isn't in `config.yaml`. `GET /v1/models` lists valid names. |
| `Address already in use` on start | Something else uses port 8000. Stop it, or use `GATEWAY_PORT=8001 uv run gateway` (and `GATEWAY_URL=http://localhost:8001 npm run dev`). |
| `Config file not found` | Run `uv run gateway` from `backend/`, or set `GATEWAY_CONFIG=/full/path/config.yaml`. |
| Ollama calls fail with "Connection error" | Ollama isn't running (`ollama serve`), or from Docker use `api_base: http://host.docker.internal:11434/v1`. |
| Reset all logs and keys | Stop the backend and delete `backend/data/gateway.db`. It is recreated empty on the next start. |

Next: [configuration and providers](05-configuration-and-providers.md).
