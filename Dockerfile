# One image with the API and the dashboard.
#   docker build -t llm-gateway .
#   docker run -p 8000:8000 --env-file backend/.env llm-gateway

# ---- Stage 1: build the React dashboard ----
FROM node:22-alpine AS frontend
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ---- Stage 2: the Python backend ----
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app/backend

# Dependencies first (cached unless uv.lock changes), then the code.
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY backend/ ./
RUN uv sync --locked --no-dev

COPY --from=frontend /app/frontend/dist /app/frontend/dist

ENV PATH="/app/backend/.venv/bin:$PATH" \
    GATEWAY_DB=/data/gateway.db \
    GATEWAY_FRONTEND_DIST=/app/frontend/dist
VOLUME /data
EXPOSE 8000
CMD ["gateway"]
