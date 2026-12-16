# 7. Docker and deployment

## Why one image?

The repository ships a single `Dockerfile` that builds the dashboard and the gateway into **one image**:

```
 Stage 1  node:22-alpine     npm ci → npm run build → frontend/dist
 Stage 2  python:3.12-slim   uv sync --locked --no-dev → copy code → copy frontend/dist
                             CMD gateway   (API at /v1 and /api, dashboard at /)
```

One container means one port, no CORS, and nothing else to run: the database is SQLite, stored on a volume.

## Run with Docker Compose

```bash
cd REPO
cp backend/.env.example backend/.env     # set GATEWAY_MASTER_KEY and provider keys
docker compose up --build                # first build takes a few minutes
```

Open http://localhost:8000 and sign in with your master key.

What `docker-compose.yml` does:

| Setting | Why |
|---|---|
| `ports: 8000:8000` | the gateway's only port |
| `env_file: backend/.env` | API keys and the master key (optional: the mock models work without it) |
| volume `gateway-data:/data` | the SQLite database survives restarts and rebuilds |
| `./backend/config.yaml` mounted read-only | edit config on your machine, then click **Reload config.yaml**; no rebuild |
| `restart: unless-stopped` | comes back after a crash or reboot |

Useful commands:

| Command | What it does |
|---|---|
| `docker compose up -d --build` | Build and start in the background |
| `docker compose logs -f` | Follow the logs |
| `docker compose down` | Stop (data is kept) |
| `docker compose down -v` | Stop and **delete** the database volume |

## Run with plain Docker

```bash
docker build -t llm-gateway .
docker run -p 8000:8000 --env-file backend/.env -v gateway-data:/data llm-gateway
```

## Deploying online

Any host that runs a Docker image works: Render, Railway, Fly.io, Google Cloud Run, a VPS. The steps are the same:

1. Push the repository to GitHub.
2. Create a service from the repository; the host finds the `Dockerfile`.
3. Set the environment variables in the host's dashboard: `GATEWAY_MASTER_KEY` (a long random value) and your
   provider keys. Never commit `.env`.
4. Expose port **8000** (or set `GATEWAY_PORT` to the port the host gives you).
5. Attach a persistent disk at `/data` if the host offers one. Without it, logs and keys are lost on every redeploy.

!!! warning "Before putting it on the internet"
    - Change `GATEWAY_MASTER_KEY`. Anyone with it can read all logs and create keys.
    - Hand out **virtual keys with budgets** to apps, never the master key.
    - Serve it over HTTPS (most hosts do this for you), so keys aren't sent in clear text.
    - SQLite is fine for one instance. To run several copies behind a load balancer, the database (and cooldown
      state, which lives in memory) would need to move to a shared store such as Postgres and Redis.

## Continuous integration

`.github/workflows/ci.yml` runs on every push and pull request:

| Job | Steps |
|---|---|
| Backend | `uv sync --locked`, `ruff check`, `pytest` |
| Frontend | `npm ci`, `npm run lint`, `npm run build` |
| Docker | build the image, start it, wait for `/api/health` to answer |

`.github/workflows/docs.yml` publishes this documentation to GitHub Pages when `docs/` changes on `main`.
One-time setup: repository **Settings → Pages → Build and deployment → Source: GitHub Actions**.
