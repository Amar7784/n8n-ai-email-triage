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


OTHER_SITE = [
    {"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"},
    {"Sec-Fetch-Site": "same-site", "Origin": "http://testserver:5678"},  # another app on the same machine
    {"Origin": "https://evil.example"},  # browsers that don't send Sec-Fetch-Site
    {"Origin": "null"},  # sandboxed frames and local files
]
OUR_PAGE_OR_N8N = [
    {"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"},
    {"Sec-Fetch-Site": "same-origin", "Origin": "https://inbox.example"},  # behind a proxy that changes Host
    {"Origin": "http://testserver"},
    {},  # n8n, curl, scripts
]


def add_alert(client):
    assert client.post("/api/alerts", json={"kind": "security", "title": "keep me"}).status_code == 201


@pytest.mark.parametrize("headers", OTHER_SITE)
def test_other_websites_cannot_wipe_the_queue(client, headers):
    add_alert(client)
    assert client.post("/api/reset", headers=headers).status_code == 403
    assert client.get("/api/alerts").json()["count"] == 1


@pytest.mark.parametrize("headers", OUR_PAGE_OR_N8N)
def test_our_page_and_n8n_can_still_make_changes(client, headers):
    add_alert(client)
    assert client.post("/api/reset", headers=headers).status_code == 200
    assert client.get("/api/alerts").json()["count"] == 0


def test_every_route_that_changes_something_is_guarded(client):
    routes = [(m, p) for p, ops in app.openapi()["paths"].items() for m in ops if m != "get"]
    assert len(routes) == 8
    for method, path in routes:
        r = client.request(method, path.replace("{draft_id}", "d_x"), headers=OTHER_SITE[0])
        assert r.status_code == 403, (method, path)
