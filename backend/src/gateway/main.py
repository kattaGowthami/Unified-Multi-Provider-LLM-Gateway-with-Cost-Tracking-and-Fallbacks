"""Builds the FastAPI app. Run it with `uv run gateway`."""

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .api import admin_router, openai_router
from .cache import Cache
from .config import GatewayConfig, load_config
from .database import Database
from .limits import KeyLimits, Limits
from .optimizer import Optimizer
from .router import Router
from .settings import Settings

log = logging.getLogger("gateway")

ERROR_TYPES = {
    401: "authentication_error",
    402: "budget_exceeded",
    403: "permission_error",
    404: "not_found_error",
    400: "invalid_request_error",
    422: "invalid_request_error",
    429: "rate_limit_error",
}


@dataclass
class Gateway:
    """Everything a request handler needs, stored on app.state.gw."""

    settings: Settings
    config: GatewayConfig
    db: Database
    router: Router
    optimizer: Optimizer
    cache: Cache
    key_limits: KeyLimits


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    config = load_config(settings.config_path)
    db = Database(settings.db_path)
    router = Router(config, limits=Limits(db))
    cache = Cache(config.cache)
    gw = Gateway(settings=settings, config=config, db=db, router=router,
                 optimizer=Optimizer(router, db, on_stop=cache.clear), cache=cache,
                 key_limits=KeyLimits(db))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with httpx.AsyncClient() as client:
            gw.router.client = client
            log.info("Gateway ready: %d model(s): %s", len(config.model_names()), ", ".join(config.model_names()))
            housekeeping = asyncio.create_task(gw.optimizer.housekeeping())
            yield
            housekeeping.cancel()
            await gw.optimizer.close()
        db.close()

    app = FastAPI(title="LLM Gateway", version=__version__, lifespan=lifespan)
    app.state.gw = gw

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["x-gateway-model", "x-gateway-deployment", "x-gateway-fallback",
                        "x-gateway-attempts", "x-gateway-cost"],
    )

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException):
        # OpenAI-style error body, so OpenAI SDKs show a useful message.
        err_type = ERROR_TYPES.get(exc.status_code, "api_error")
        return JSONResponse(
            {"error": {"message": exc.detail, "type": err_type, "code": exc.status_code}},
            status_code=exc.status_code, headers=exc.headers,
        )

    app.include_router(openai_router)
    app.include_router(admin_router)

    # Serve the built dashboard (frontend/dist) at / when it exists.
    if settings.frontend_dist.is_dir():
        app.mount("/", StaticFiles(directory=settings.frontend_dist, html=True), name="frontend")
    else:
        @app.get("/", include_in_schema=False)
        async def root():
            return {"name": "LLM Gateway", "docs": "/docs", "dashboard": "run the frontend (see README)"}

    return app


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = Settings()
    uvicorn.run("gateway.main:create_app", factory=True, host=settings.host, port=settings.port)


if __name__ == "__main__":
    run()
