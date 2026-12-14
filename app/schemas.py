"""Request and response models shared by the API, the classifier and the queue."""

import hashlib
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

Category = Literal[
    "order_status",
    "refund_request",
    "billing",
    "technical_support",
    "sales_inquiry",
    "partnership",
    "complaint",
    "spam",
    "phishing",
    "auto_reply",
    "other",
]
Urgency = Literal["low", "normal", "high", "urgent"]
Sentiment = Literal["positive", "neutral", "negative"]
# reply    : draft a reply and queue it for approval
# escalate : alert a person, and still queue a holding draft for them
# ignore   : no reply (spam, auto-replies, newsletters)
# security : possible phishing, alert security, never reply
Route = Literal["reply", "escalate", "ignore", "security"]

CATEGORIES: tuple[str, ...] = Category.__args__  # type: ignore[attr-defined]

TEAM_BY_CATEGORY: dict[str, str] = {
    "order_status": "support",
    "refund_request": "support",
    "technical_support": "support",
    "billing": "billing",
    "sales_inquiry": "sales",
    "partnership": "partnerships",
    "complaint": "customer-care",
    "spam": "none",
    "auto_reply": "none",
    "phishing": "security",
    "other": "support",
}


class Email(BaseModel):
    """One incoming email in the shape every n8n trigger is mapped to."""

    message_id: str = ""
    thread_id: str = ""
    from_email: str = Field(min_length=3, max_length=320)
    from_name: str = Field(default="", max_length=200)
    to: str = Field(default="", max_length=320)
    subject: str = Field(default="", max_length=998)
    body: str = Field(default="", max_length=50_000)
    received_at: str = ""
    source: str = Field(default="webhook", max_length=40)
    headers: dict[str, str] = Field(default_factory=dict)

    @field_validator("from_email")
    @classmethod
    def _looks_like_address(cls, v: str) -> str:
        v = v.strip()
        # Accept "Name <addr>" from some triggers.
        if "<" in v and v.endswith(">"):
            v = v[v.rindex("<") + 1 : -1].strip()
        if "@" not in v or " " in v:
            raise ValueError("from_email must be an email address")
        return v.lower()

    @model_validator(mode="after")
    def _fill_message_id(self) -> "Email":
        # n8n retries and duplicate triggers must not queue two drafts for one email, so every
        # email needs a stable id. Use the provider's id when there is one, else a content hash.
        if not self.message_id:
            digest = hashlib.sha256(f"{self.from_email}\n{self.subject}\n{self.body}".encode()).hexdigest()[:16]
            self.message_id = f"hash-{digest}"
        return self

    @property
    def first_name(self) -> str:
        name = self.from_name.strip()
        if name:
            return name.split()[0].strip(",")
        return ""


class Entities(BaseModel):
    order_ids: list[str] = Field(default_factory=list)
    amounts: list[str] = Field(default_factory=list)
    links: list[str] = Field(default_factory=list)


class TriageResult(BaseModel):
    message_id: str
    category: Category
    urgency: Urgency
    sentiment: Sentiment
    route: Route
    team: str
    summary: str
    entities: Entities
    draft_reply: str | None = None
    reply_subject: str | None = None
    flags: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
    provider: str


class LLMTriage(BaseModel):
    """What the model is asked to return. Routing, flags and guardrails are decided in code."""

    category: Category
    urgency: Urgency
    sentiment: Sentiment
    summary: str = Field(max_length=400)
    order_ids: list[str] = Field(default_factory=list)
    draft_reply: str | None = Field(default=None, max_length=4000)
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)


class QueueRequest(BaseModel):
    email: Email
    triage: TriageResult


class ApproveRequest(BaseModel):
    reviewer: str = Field(min_length=1, max_length=100)
    edited_reply: str | None = Field(default=None, max_length=8000)


class RejectRequest(BaseModel):
    reviewer: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=1000)


class AlertRequest(BaseModel):
    kind: Literal["escalation", "security", "workflow_error", "triage_failed"]
    title: str = Field(min_length=1, max_length=300)
    message_id: str = ""
    detail: dict = Field(default_factory=dict)


class OutboxRequest(BaseModel):
    """Called by the n8n send workflow in demo mode, in place of a real Gmail/SMTP send."""

    draft_id: str
    to: str
    subject: str
    body: str
    sent_by: Literal["n8n-demo-sender", "gmail", "smtp"] = "n8n-demo-sender"
    # The id Gmail/SMTP gave the sent message. Required for real senders, so a disabled or
    # failed send node can't mark a draft as sent.
    provider_message_id: str = ""

    @model_validator(mode="after")
    def _real_send_needs_id(self) -> "OutboxRequest":
        if self.sent_by != "n8n-demo-sender" and not self.provider_message_id.strip():
            raise ValueError("a real send must include the provider_message_id it got back")
        return self
