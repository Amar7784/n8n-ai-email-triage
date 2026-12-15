"""Who may use the API: a startup check for SERVICE_TOKEN, and a guard against requests made by other websites."""
from __future__ import annotations

from urllib.parse import urlsplit

from starlette.requests import Request

from .config import Settings

MIN_TOKEN_LENGTH = 32
READ_ONLY = {"GET", "HEAD", "OPTIONS"}


def check_auth(settings: Settings) -> None:
    """Raise ValueError if REQUIRE_AUTH is on (the Docker image sets it) and the API would be open or easy to guess."""
    if not settings.require_auth:
        return
    if len(settings.service_token) < MIN_TOKEN_LENGTH:
        raise ValueError(
            f"SERVICE_TOKEN must be a random value of at least {MIN_TOKEN_LENGTH} characters, because REQUIRE_AUTH is on. "
            'Generate one with: python3 -c "import secrets; print(secrets.token_urlsafe(32))". Or set REQUIRE_AUTH=false if only you can reach the port.'
        )


def from_another_site(request: Request) -> bool:
    """True if a browser is sending this change on behalf of a page that isn't ours (CSRF).

    Without a token, any web page the reviewer visits could otherwise make their browser POST to localhost.
    n8n, curl and scripts send neither header, so they are not affected."""
    if request.method in READ_ONLY:
        return False
    site = request.headers.get("sec-fetch-site")
    if site:  # set by the browser itself; a page can't fake it
        return site not in ("same-origin", "none")
    origin = request.headers.get("origin")  # older browsers, and plain http on a network address
    return origin is not None and urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower()
