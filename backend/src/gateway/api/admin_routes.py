"""Admin API used by the dashboard. Everything except /api/health needs the master key."""

import hashlib
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ..auth import require_admin
from ..config import load_config
from ..pricing import get_price
from ..providers import SUPPORTED_PROVIDERS, get_provider

router = APIRouter(prefix="/api", tags=["admin"])
admin = [Depends(require_admin)]


class NewKey(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    max_budget: float | None = Field(default=None, ge=0)
    models: list[str] | None = None
    rpm: int | None = Field(default=None, ge=1)
    rpd: int | None = Field(default=None, ge=1)
    default_model: str | None = None  # used when the app asks for model "auto"


class Outage(BaseModel):
    down: bool


class KeyRates(BaseModel):
    rpm: int | None = Field(default=None, ge=1)
    rpd: int | None = Field(default=None, ge=1)


@router.get("/health")
async def health(request: Request):
    gw = request.app.state.gw
    return {"status": "ok", "models": len(gw.config.model_names()), "deployments": len(gw.config.deployments)}


@router.get("/me", dependencies=admin)
async def me():
    return {"admin": True}


@router.get("/stats", dependencies=admin)
async def stats(request: Request, days: int = Query(7, ge=1, le=90)):
    return request.app.state.gw.db.stats(days)


@router.get("/logs", dependencies=admin)
async def logs(
    request: Request,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    model: str | None = None,
    status: str | None = Query(None, pattern="^(success|error)$"),
):
    return request.app.state.gw.db.list_logs(limit, offset, model, status)


@router.get("/models", dependencies=admin)
async def models(request: Request):
    gw = request.app.state.gw
    items = []
    for dep in gw.config.deployments:
        price = get_price(dep)
        try:
            needs_key = get_provider(dep.provider).requires_api_key
        except Exception:
            needs_key = False
        items.append({
            "name": dep.name,
            "type": dep.type,
            "provider": dep.provider,
            "model": dep.model,
            "api_base": dep.api_base,
            "has_api_key": bool(dep.api_key) or not needs_key,
            "input_cost_per_1m": price[0] if price else None,
            "output_cost_per_1m": price[1] if price else None,
            "weight": dep.weight,
            "simulated_outage": dep.name in gw.router.outages,
            "cooling_down": gw.router.is_cooling_down(dep),
            "quota": gw.router.limits.usage(dep),
        })
    return {
        "deployments": items,
        "fallbacks": gw.config.fallbacks,
        "router": gw.config.router.__dict__,
        "supported_providers": SUPPORTED_PROVIDERS,
    }


@router.put("/models/{name}/outage", dependencies=admin)
async def simulate_outage(name: str, body: Outage, request: Request):
    """Pretend a model is down, to see the fallbacks work. Affects everyone who uses the model."""
    gw = request.app.state.gw
    if name not in gw.config.model_names():
        raise HTTPException(404, "Model not found")
    gw.router.simulate_outage(name, body.down)
    return {"model": name, "down": body.down}


@router.post("/config/reload", dependencies=admin)
async def reload_config(request: Request):
    gw = request.app.state.gw
    try:
        config = load_config(gw.settings.config_path)
    except Exception as e:
        raise HTTPException(400, f"Could not load config: {e}") from e
    gw.config = config
    gw.router.config = config
    gw.optimizer.reload()
    gw.cache.settings = config.cache
    gw.cache.clear()
    return {"status": "reloaded", "models": config.model_names()}


@router.get("/optimizer", dependencies=admin)
async def optimizer(request: Request):
    return request.app.state.gw.optimizer.report()


@router.post("/optimizer/{experiment}/{task}/{action}", dependencies=admin)
async def optimizer_action(experiment: str, task: str, action: Literal["promote", "rollback", "restart"],
                           request: Request):
    try:
        return request.app.state.gw.optimizer.manual(experiment, task, action)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(409, str(e)) from e


class Review(BaseModel):
    winner: Literal["a", "b", "tie"]


def _candidate_side(pair_id: int) -> str:
    """Reviewers must not know which answer is the cheap one, so its side varies."""
    return "a" if hashlib.sha256(str(pair_id).encode()).digest()[0] % 2 else "b"


@router.get("/optimizer/review", dependencies=admin)
async def next_review(request: Request):
    pair = request.app.state.gw.optimizer.store.next_review()
    if not pair:
        return {"pair": None}
    texts = [pair["candidate_text"], pair["baseline_text"]]
    a, b = texts if _candidate_side(pair["id"]) == "a" else reversed(texts)
    return {"pair": {"id": pair["id"], "task": pair["segment"], "prompt": pair["prompt"], "a": a, "b": b}}


@router.post("/optimizer/review/{pair_id}", dependencies=admin)
async def submit_review(pair_id: int, body: Review, request: Request):
    store = request.app.state.gw.optimizer.store
    pair = store.pair(pair_id)
    if not pair:
        raise HTTPException(404, "Comparison not found")
    human = "tie" if body.winner == "tie" else "better" if body.winner == _candidate_side(pair_id) else "worse"
    store.set_human_verdict(pair_id, human)
    return {"human": human, "judge": pair["verdict"], "judge_reason": pair["reason"]}


@router.get("/keys", dependencies=admin)
async def list_keys(request: Request):
    return request.app.state.gw.db.list_keys()


@router.post("/keys", dependencies=admin, status_code=201)
async def create_key(body: NewKey, request: Request):
    gw = request.app.state.gw
    asked = [*(body.models or []), *([body.default_model] if body.default_model else [])]
    unknown = [m for m in asked if m not in gw.config.model_names()]
    if unknown:
        raise HTTPException(400, f"Unknown models: {unknown}")
    if body.models and body.default_model and body.default_model not in body.models:
        raise HTTPException(400, "The default model must be one of the allowed models.")
    raw, row = gw.db.create_key(body.name, body.max_budget, body.models, body.rpm, body.rpd, body.default_model)
    return {**row, "key": raw}  # the raw key is shown once and never stored


@router.put("/keys/{key_id}/limits", dependencies=admin)
async def set_key_limits(key_id: int, body: KeyRates, request: Request):
    db = request.app.state.gw.db
    if not db.set_key_limits(key_id, body.rpm, body.rpd):
        raise HTTPException(404, "Key not found")
    return db.get_key(key_id)


@router.delete("/keys/{key_id}", dependencies=admin)
async def revoke_key(key_id: int, request: Request):
    if not request.app.state.gw.db.revoke_key(key_id):
        raise HTTPException(404, "Key not found")
    return {"status": "revoked", "id": key_id}
