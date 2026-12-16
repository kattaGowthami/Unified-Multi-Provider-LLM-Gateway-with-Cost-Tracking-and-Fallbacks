"""Runtime settings, read from environment variables (and a .env file)."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_DIR = BACKEND_DIR.parent

# backend/.env wins over a .env in the project root.
load_dotenv(BACKEND_DIR / ".env")
load_dotenv(PROJECT_DIR / ".env")


def _env_path(name: str, default: Path) -> Path:
    value = os.getenv(name)
    return Path(value) if value else default


@dataclass
class Settings:
    master_key: str = field(default_factory=lambda: os.getenv("GATEWAY_MASTER_KEY", "sk-master-change-me"))
    config_path: Path = field(default_factory=lambda: _env_path("GATEWAY_CONFIG", BACKEND_DIR / "config.yaml"))
    db_path: Path = field(default_factory=lambda: _env_path("GATEWAY_DB", BACKEND_DIR / "data" / "gateway.db"))
    frontend_dist: Path = field(
        default_factory=lambda: _env_path("GATEWAY_FRONTEND_DIST", PROJECT_DIR / "frontend" / "dist")
    )
    host: str = field(default_factory=lambda: os.getenv("GATEWAY_HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: int(os.getenv("GATEWAY_PORT", "8000")))
    cors_origins: list[str] = field(
        default_factory=lambda: os.getenv(
            "GATEWAY_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
        ).split(",")
    )
