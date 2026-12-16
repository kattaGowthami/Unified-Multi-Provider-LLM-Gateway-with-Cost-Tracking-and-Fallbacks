"""Admin API used by the dashboard. Everything except /api/health needs the master key."""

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
            "provider": dep.provider,
            "model": dep.model,
            "api_base": dep.api_base,
            "has_api_key": bool(dep.api_key) or not needs_key,
            "input_cost_per_1m": price[0] if price else None,
            "output_cost_per_1m": price[1] if price else None,
            "weight": dep.weight,
            "cooling_down": gw.router.is_cooling_down(dep),
        })
    return {
        "deployments": items,
        "fallbacks": gw.config.fallbacks,
        "router": gw.config.router.__dict__,
        "supported_providers": SUPPORTED_PROVIDERS,
    }


@router.post("/config/reload", dependencies=admin)
async def reload_config(request: Request):
    gw = request.app.state.gw
    try:
        config = load_config(gw.settings.config_path)
    except Exception as e:
        raise HTTPException(400, f"Could not load config: {e}") from e
    gw.config = config
    gw.router.config = config
    return {"status": "reloaded", "models": config.model_names()}


@router.get("/keys", dependencies=admin)
async def list_keys(request: Request):
    return request.app.state.gw.db.list_keys()


@router.post("/keys", dependencies=admin, status_code=201)
async def create_key(body: NewKey, request: Request):
    gw = request.app.state.gw
    unknown = [m for m in (body.models or []) if m not in gw.config.model_names()]
    if unknown:
        raise HTTPException(400, f"Unknown models: {unknown}")
    raw, row = gw.db.create_key(body.name, body.max_budget, body.models)
    return {**row, "key": raw}  # the raw key is shown once and never stored


@router.delete("/keys/{key_id}", dependencies=admin)
async def revoke_key(key_id: int, request: Request):
    if not request.app.state.gw.db.revoke_key(key_id):
        raise HTTPException(404, "Key not found")
    return {"status": "revoked", "id": key_id}
