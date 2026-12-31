"""Settings, read from environment variables or a .env file."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # mock      : offline keyword classifier and reply templates, no key, no network (default; used by the tests)
    # openai    : OpenAI, or any OpenAI-compatible API (Ollama, vLLM, LM Studio, Groq...) via OPENAI_BASE_URL
    # anthropic : Claude via the Anthropic API
    llm_provider: Literal["mock", "openai", "anthropic"] = "mock"

    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    openai_base_url: str = "https://api.openai.com/v1"

    anthropic_api_key: str = ""
    anthropic_model: str = "claude-haiku-5-5"

    llm_timeout_seconds: float = 30.0

    # Who the replies come from. Used in drafts and in the prompt.
    company_name: str = "Kestrel Outdoor Co."
    support_signature: str = "The Kestrel Outdoor support team"
    # Links a draft may contain. Anything else is flagged for the reviewer.
    allowed_link_domains: str = "kestreloutdoor.example"

    # Optional bearer token for the /api routes. Empty means no auth (fine on a private Docker network).
    service_token: str = ""
    # Refuse to start without a real token. The Docker image turns this on.
    require_auth: bool = False

    # When a reviewer approves a draft, the service POSTs it here: the n8n "Send approved reply" webhook.
    # Empty means approved drafts just wait in the queue as "approved".
    send_webhook_url: str = ""
    # Shared secret sent as X-InboxFlow-Token on that call. Put the same value in the send workflow's
    # webhookToken (and in the triage workflow's, for whoever posts inbound email). Empty means no header.
    webhook_token: str = ""

    # Where the queue, alerts and outbox are kept between restarts.
    state_file: Path = ROOT / "data" / "state" / "inboxflow.json"
    data_dir: Path = ROOT / "data"

    max_body_chars: int = 20_000

    @property
    def link_domains(self) -> list[str]:
        return [d.strip().lower() for d in self.allowed_link_domains.split(",") if d.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
