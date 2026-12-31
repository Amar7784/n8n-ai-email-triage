"""InboxFlow service: the Python side of the n8n workflow.

n8n handles triggers, routing, retries and the hand-offs to Gmail/Slack. This service does
the parts that are easier to test in Python: the AI triage, the guardrails, and the
approval queue a person works from.
"""

import json
import logging
import secrets
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .auth import check_auth, from_another_site
from .config import Settings, get_settings
from .schemas import AlertRequest, ApproveRequest, Email, OutboxRequest, QueueRequest, RejectRequest, TriageResult
from .store import Conflict, NotFound, Store
from .triage import triage_email

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("inboxflow")

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    check_auth(get_settings())
    yield


app = FastAPI(
    title="InboxFlow triage service",
    version="1.0.0",
    description="AI email triage, guardrails and a human approval queue, called from n8n.",
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def refuse_other_sites(request: Request, call_next):
    if from_another_site(request):
        return JSONResponse({"detail": "requests from other websites are not allowed"}, status_code=403)
    return await call_next(request)


@lru_cache
def get_store() -> Store:
    return Store(get_settings().state_file)


def require_token(
    authorization: str = Header(default=""), settings: Settings = Depends(get_settings)
) -> None:
    if not settings.service_token:
        return
    expected = f"Bearer {settings.service_token}"
    if not secrets.compare_digest(authorization.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="missing or wrong bearer token")


api = [Depends(require_token)]


@app.get("/", include_in_schema=False)
def review_page() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health(settings: Settings = Depends(get_settings)) -> dict:
    return {"status": "ok", "provider": settings.llm_provider, "auth": bool(settings.service_token)}


@app.get("/api/samples", dependencies=api)
def samples(settings: Settings = Depends(get_settings)) -> dict:
    """The made-up sample emails, for the workflow's manual trigger."""
    data = json.loads((settings.data_dir / "sample_emails.json").read_text(encoding="utf-8"))
    emails = [{k: v for k, v in e.items() if k != "expected"} | {"source": "sample"} for e in data["emails"]]
    return {"count": len(emails), "emails": emails}


@app.post("/api/triage", dependencies=api)
def triage(email: Email, settings: Settings = Depends(get_settings)) -> TriageResult:
    result = triage_email(email, settings)
    log.info("triaged %s: %s/%s -> %s %s", email.message_id, result.category, result.urgency, result.route, result.flags)
    return result


@app.post("/api/drafts", dependencies=api, status_code=201)
def queue_draft(req: QueueRequest, store: Store = Depends(get_store)) -> dict:
    try:
        draft, created = store.add_draft(req.email, req.triage)
    except Conflict as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"created": created, "draft": draft}


@app.get("/api/drafts", dependencies=api)
def list_drafts(status: str | None = Query(default=None), store: Store = Depends(get_store)) -> dict:
    items = store.list_drafts(status)
    return {"count": len(items), "drafts": items}


@app.get("/api/drafts/{draft_id}", dependencies=api)
def get_draft(draft_id: str, store: Store = Depends(get_store)) -> dict:
    try:
        return store.get_draft(draft_id)
    except NotFound as e:
        raise HTTPException(status_code=404, detail="draft not found") from e


@app.post("/api/drafts/{draft_id}/approve", dependencies=api)
def approve(
    draft_id: str,
    req: ApproveRequest,
    store: Store = Depends(get_store),
    settings: Settings = Depends(get_settings),
) -> dict:
    try:
        draft = store.approve(draft_id, req.reviewer, req.edited_reply)
    except NotFound as e:
        raise HTTPException(status_code=404, detail="draft not found") from e
    except Conflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return _hand_off(draft, store, settings)


@app.post("/api/drafts/{draft_id}/send", dependencies=api)
def retry_send(draft_id: str, store: Store = Depends(get_store), settings: Settings = Depends(get_settings)) -> dict:
    """Hand an approved draft to n8n again, e.g. after the send workflow was down."""
    try:
        draft = store.get_draft(draft_id)
    except NotFound as e:
        raise HTTPException(status_code=404, detail="draft not found") from e
    if draft["status"] != "approved":
        raise HTTPException(status_code=409, detail=f"only approved drafts can be sent; this one is {draft['status']}")
    return _hand_off(draft, store, settings)


def _hand_off(draft: dict, store: Store, settings: Settings) -> dict:
    """Give the approved reply to the n8n 'Send approved reply' workflow. Only approved drafts reach here."""
    if not settings.send_webhook_url:
        return {"draft": draft, "handed_off": False, "detail": "SEND_WEBHOOK_URL not set; approved draft waits in the queue"}
    payload = {
        "draft_id": draft["id"],
        "to": draft["to"],
        "subject": draft["subject"],
        "body": draft["reply"],
        "thread_id": draft["thread_id"],
        "message_id": draft["message_id"],
        "approved_by": draft["reviewed_by"],
    }
    try:
        headers = {"X-InboxFlow-Token": settings.webhook_token} if settings.webhook_token else {}
        r = httpx.post(settings.send_webhook_url, json=payload, headers=headers, timeout=15)
        r.raise_for_status()
        draft = store.record_handoff(draft["id"], True, f"n8n answered {r.status_code}")
        return {"draft": draft, "handed_off": True}
    except httpx.HTTPError as e:
        log.warning("hand-off of %s to n8n failed: %s", draft["id"], e)
        draft = store.record_handoff(draft["id"], False, type(e).__name__)
        return {"draft": draft, "handed_off": False, "detail": "n8n send webhook failed; retry with POST /api/drafts/{id}/send"}


@app.post("/api/drafts/{draft_id}/reject", dependencies=api)
def reject(draft_id: str, req: RejectRequest, store: Store = Depends(get_store)) -> dict:
    try:
        return {"draft": store.reject(draft_id, req.reviewer, req.reason)}
    except NotFound as e:
        raise HTTPException(status_code=404, detail="draft not found") from e
    except Conflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


@app.post("/api/alerts", dependencies=api, status_code=201)
def add_alert(req: AlertRequest, store: Store = Depends(get_store)) -> dict:
    alert, created = store.add_alert(req)
    return {"created": created, "alert": alert}


@app.get("/api/alerts", dependencies=api)
def list_alerts(store: Store = Depends(get_store)) -> dict:
    items = store.alerts()
    return {"count": len(items), "alerts": items}


@app.post("/api/outbox", dependencies=api, status_code=201)
def outbox_send(req: OutboxRequest, store: Store = Depends(get_store)) -> dict:
    """Demo stand-in for Gmail/SMTP: records the message as sent. Refuses anything not approved."""
    try:
        return {"sent": store.mark_sent(req)}
    except NotFound as e:
        raise HTTPException(status_code=404, detail="draft not found") from e
    except Conflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


@app.get("/api/outbox", dependencies=api)
def list_outbox(store: Store = Depends(get_store)) -> dict:
    items = store.outbox()
    return {"count": len(items), "messages": items}


@app.get("/api/stats", dependencies=api)
def stats(store: Store = Depends(get_store)) -> dict:
    return store.stats()


@app.post("/api/reset", dependencies=api)
def reset(store: Store = Depends(get_store)) -> dict:
    """Clear the queue, alerts and outbox (for re-running the demo)."""
    store.reset()
    return {"reset": True}
