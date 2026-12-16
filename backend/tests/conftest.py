from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from gateway.main import create_app
from gateway.settings import Settings

MASTER = "sk-test-master"

TEST_CONFIG = {
    "models": [
        {"name": "good", "provider": "mock", "model": "good-1", "input_cost_per_1m": 1000, "output_cost_per_1m": 2000},
        {"name": "broken", "provider": "mock", "model": "broken-1", "fail_rate": 1.0, "fail_status": 503},
        {"name": "bad-request", "provider": "mock", "model": "bad-1", "fail_rate": 1.0, "fail_status": 400},
        {"name": "no-key", "provider": "openai", "model": "gpt-4o-mini"},
    ],
    "fallbacks": {"broken": ["good"], "no-key": ["good"]},
    "router": {"num_retries": 1, "retry_backoff": 0, "cooldown_seconds": 30},
}


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump(TEST_CONFIG))
    return Settings(
        master_key=MASTER,
        config_path=config_path,
        db_path=tmp_path / "test.db",
        frontend_dist=tmp_path / "no-dist",
    )


@pytest.fixture
def client(settings: Settings):
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.fixture
def admin() -> dict[str, str]:
    return {"Authorization": f"Bearer {MASTER}"}


def chat(client, headers, model="good", **extra):
    body = {"model": model, "messages": [{"role": "user", "content": "hello there"}], **extra}
    return client.post("/v1/chat/completions", json=body, headers=headers)
