from .admin_routes import router as admin_router
from .openai_routes import router as openai_router

__all__ = ["admin_router", "openai_router"]
