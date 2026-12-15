"""Nobody can use the API without a token once it is reachable from a network."""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "unit-test-token-0123456789-abcdefghij"


def start(monkeypatch, **settings):
    """Run the app's startup the way uvicorn does, with these settings."""
    monkeypatch.setattr("app.main.get_settings", lambda: Settings(_env_file=None, **settings))
    with TestClient(app) as c:
        return c.get("/api/health").status_code


@pytest.mark.parametrize("token", ["", "change-me", "x" * 31])
def test_refuses_to_start_open_or_with_a_weak_token(monkeypatch, token):
    with pytest.raises(ValueError, match="SERVICE_TOKEN"):
        start(monkeypatch, require_auth=True, service_token=token)


def test_starts_with_a_real_token(monkeypatch):
    assert start(monkeypatch, require_auth=True, service_token=TOKEN) == 200


def test_docker_is_closed_by_default():
    """The image insists on a token, and Compose (which doesn't) only listens on this computer."""
    assert re.search(r"^ENV REQUIRE_AUTH=true$", (ROOT / "Dockerfile").read_text(encoding="utf-8"), re.MULTILINE)
    ports = re.findall(r'^\s+- "([\d.:]+)"', (ROOT / "docker-compose.yml").read_text(encoding="utf-8"), re.MULTILINE)
    assert len(ports) == 2 and all(p.startswith("127.0.0.1:") for p in ports)
