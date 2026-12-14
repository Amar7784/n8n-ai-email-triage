import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import ROOT, Settings, get_settings
from app.main import app, get_store
from app.store import Store


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(_env_file=None, llm_provider="mock", state_file=tmp_path / "state.json", data_dir=ROOT / "data")


@pytest.fixture
def store(settings: Settings) -> Store:
    return Store(settings.state_file)


@pytest.fixture
def client(settings: Settings, store: Store):
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_store] = lambda: store
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture(scope="session")
def samples() -> list[dict]:
    return json.loads((ROOT / "data" / "sample_emails.json").read_text(encoding="utf-8"))["emails"]


def email_payload(sample: dict) -> dict:
    return {k: v for k, v in sample.items() if k != "expected"}
