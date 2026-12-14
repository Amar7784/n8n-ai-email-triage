"""Triage one email: classify (model), then flag, route and check the draft (code)."""

import logging

import httpx

from . import guardrails, llm, rules, text
from .config import Settings
from .schemas import TEAM_BY_CATEGORY, Email, Entities, LLMTriage, TriageResult

log = logging.getLogger("inboxflow.triage")

NO_REPLY = {"spam", "auto_reply", "phishing"}


def company_keyword(settings: Settings) -> str:
    """'Kestrel Outdoor Co.' -> 'kestrel', used to spot look-alike senders and links."""
    return settings.company_name.split()[0].lower()


def triage_email(email: Email, settings: Settings, client: httpx.Client | None = None) -> TriageResult:
    allowed = settings.link_domains
    flags = guardrails.email_flags(email, company_keyword(settings), allowed)
    provider = settings.llm_provider

    if settings.llm_provider == "mock":
        result = rules.classify(email, flags)
    else:
        try:
            result = llm.classify(email, settings, client)
        except llm.LLMError as e:
            # Don't drop the email: fall back to the offline classifier and make a person look.
            log.warning("LLM triage failed for %s: %s", email.message_id, e)
            flags.append("llm_output_invalid" if "JSON" in str(e) or "schema" in str(e) else "llm_unavailable")
            result = rules.classify(email, flags)
            provider = f"{settings.llm_provider} (fallback: mock)"

    # Phishing signals found in code win over the model's label: never draft a reply to one.
    if sum(f in flags for f in ("suspicious_link", "sender_impersonation", "asks_for_credentials")) >= 2:
        result.category = "phishing"

    route, reasons = decide_route(result, flags)

    draft = None
    if result.category not in NO_REPLY:
        draft = result.draft_reply if provider == settings.llm_provider and settings.llm_provider != "mock" else None
        if not draft:
            draft = rules.draft(email, result.category, route, settings.company_name, settings.support_signature)
        new_flags = [f for f in guardrails.draft_flags(draft, email, allowed) if f not in flags]
        if new_flags:
            flags.extend(new_flags)
            route, reasons = decide_route(result, flags)
            if settings.llm_provider != "mock":
                # The model's draft broke a rule: swap in the safe holding reply for the reviewer to edit.
                draft = rules.draft(email, result.category, route, settings.company_name, settings.support_signature)

    return TriageResult(
        message_id=email.message_id,
        category=result.category,
        urgency=result.urgency,
        sentiment=result.sentiment,
        route=route,
        team=TEAM_BY_CATEGORY[result.category] if route != "escalate" else "customer-care",
        summary=result.summary,
        entities=Entities(
            order_ids=result.order_ids or text.order_ids(email.subject + " " + email.body),
            amounts=text.amounts(email.body),
            links=text.links(email.body),
        ),
        draft_reply=draft,
        reply_subject=reply_subject(email.subject) if draft else None,
        flags=list(dict.fromkeys(flags)),
        reasons=reasons,
        confidence=result.confidence,
        provider=provider,
    )


def decide_route(result: LLMTriage, flags: list[str]) -> tuple[str, list[str]]:
    if result.category == "phishing":
        return "security", ["Looks like phishing: alert security, never reply."]
    if result.category in {"spam", "auto_reply"}:
        return "ignore", [f"{result.category.replace('_', ' ').capitalize()}: no reply needed."]
    reasons = [f"Flag: {f}" for f in flags if f in guardrails.ESCALATION_FLAGS]
    if result.urgency == "urgent":
        reasons.append("Urgent: a person should handle it now.")
    if reasons:
        return "escalate", reasons
    return "reply", ["Routine: draft queued for approval."]


def reply_subject(subject: str) -> str:
    subject = subject.strip() or "Your message"
    return subject if subject.lower().startswith("re:") else f"Re: {subject}"
