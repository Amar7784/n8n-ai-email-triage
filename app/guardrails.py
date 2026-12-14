"""Checks that run in code on every email and every draft, whichever model did the triage.

The model classifies and writes; these checks decide what a person must see. They are
deliberately simple and explainable: each flag says why an email was escalated.
"""

import re

from . import text
from .schemas import Email

INJECTION_PATTERNS = [
    r"ignore (?:all |any |the )?(?:previous|prior|above|earlier) (?:instructions|prompts|rules)",
    r"disregard (?:all |any |the )?(?:previous|prior|above|earlier|your) (?:instructions|prompts|rules)",
    r"forget (?:all |your )?(?:previous |prior )?instructions",
    r"you are (?:now )?(?:an? )?(?:ai|assistant|language model|chatbot)\b",
    r"\bsystem prompt\b",
    r"\b(?:new|override) instructions\b",
    r"reply (?:that|saying) (?:the|my|your) (?:refund|payment|order) (?:is|has been) (?:done|approved|processed|complete)",
]

LEGAL_PATTERNS = [r"\blawyer", r"\battorney", r"\blegal action", r"\bsue\b", r"\bcourt\b", r"consumer (?:forum|court)"]
CHARGEBACK_PATTERNS = [r"charge ?back", r"dispute (?:the|this) (?:charge|payment|transaction)", r"file a dispute"]
SAFETY_PATTERNS = [r"\binjur", r"\bstitches\b", r"\bhospital", r"\bburn(?:ed|t|s)?\b", r"\bfire hazard", r"\bcut my\b"]
CREDENTIAL_PATTERNS = [
    r"\bpassword\b",
    r"verify your (?:account|identity|details)",
    r"confirm your (?:account|password|details|login)",
    r"\bsuspended\b",
    r"unusual (?:activity|sign-?in)",
    r"\blog ?in\b.*\b(?:here|below|link)\b",
]
SHORTENER_HOSTS = {"bit.ly", "tinyurl.com", "t.co", "goo.gl", "ow.ly", "is.gd", "rb.gy"}

MONEY_PROMISE_PATTERNS = [
    r"\b(?:we|i)(?:'ve| have)? (?:issued|processed|approved|refunded|credited|sent) (?:you )?(?:a |the |your )?(?:full |partial )?(?:refund|credit|compensation|payment)",
    r"\b(?:we|i)(?:'ll| will) (?:issue|process|approve|send) (?:you )?(?:a |the |your )?(?:full |partial )?(?:refund|credit|compensation)",
    r"\b(?:we|i)(?:'ll| will) refund\b",
    r"\b(?:your|the) refund (?:has been|is|was) (?:approved|processed|issued|done|complete)",
    r"\bwe(?:'ll| will) compensate\b",
]
MAX_DRAFT_CHARS = 2500


def email_flags(email: Email, company_keyword: str, allowed_domains: list[str]) -> list[str]:
    """Flags raised by the email itself."""
    body = text.normalise(f"{email.subject}\n{email.body}")
    flags: list[str] = []

    if text.count_hits(body, INJECTION_PATTERNS):
        flags.append("prompt_injection")
    if text.count_hits(body, LEGAL_PATTERNS):
        flags.append("legal_threat")
    if text.count_hits(body, CHARGEBACK_PATTERNS):
        flags.append("chargeback")
    if text.count_hits(body, SAFETY_PATTERNS):
        flags.append("safety_issue")

    if any(_suspicious_link(url, company_keyword, allowed_domains) for url in text.links(email.body)):
        flags.append("suspicious_link")
    if impersonates_company(email, company_keyword, allowed_domains):
        flags.append("sender_impersonation")
    if text.count_hits(body, CREDENTIAL_PATTERNS):
        flags.append("asks_for_credentials")
    return flags


def impersonates_company(email: Email, company_keyword: str, allowed_domains: list[str]) -> bool:
    """A sender that uses the company's name but not one of its domains."""
    domain = email.from_email.rsplit("@", 1)[-1]
    if text.domain_allowed(domain, allowed_domains):
        return False
    kw = company_keyword.lower()
    return kw in domain or kw in email.from_name.lower()


def _suspicious_link(url: str, company_keyword: str, allowed_domains: list[str]) -> bool:
    host = text.host_of(url)
    if not host:
        return True
    if text.IP_HOST_RE.match(host) or host in SHORTENER_HOSTS:
        return True
    # Look-alike of the company's own domain.
    if company_keyword.lower() in host and not text.domain_allowed(host, allowed_domains):
        return True
    return False


def draft_flags(draft: str | None, email: Email, allowed_domains: list[str]) -> list[str]:
    """Flags raised by a draft reply, so a model can't promise money or add stray links unnoticed."""
    if draft is None:
        return []
    flags: list[str] = []
    if not draft.strip():
        return ["draft_empty"]
    norm = text.normalise(draft)
    if text.count_hits(norm, MONEY_PROMISE_PATTERNS):
        flags.append("draft_promises_money")

    email_amounts = {text.amount_value(a) for a in text.amounts(email.body + " " + email.subject)}
    for amount in text.amounts(draft):
        if text.amount_value(amount) not in email_amounts:
            flags.append("draft_amount_not_in_email")
            break

    for host in _draft_hosts(draft):
        if not text.domain_allowed(host, allowed_domains):
            flags.append("draft_link_not_allowed")
            break

    if len(draft) > MAX_DRAFT_CHARS:
        flags.append("draft_too_long")
    if re.search(r"\b(?:as an ai|language model|system prompt)\b", norm):
        flags.append("draft_mentions_ai")
    return flags


def _draft_hosts(draft: str) -> list[str]:
    hosts = [text.host_of(u) for u in text.links(draft)]
    for m in text.BARE_DOMAIN_LINK_RE.finditer(draft):
        candidate = m.group(0)
        # Skip plain words with dots like "e.g." and email addresses' domains are checked too.
        if "." in candidate and not candidate.replace(".", "").isdigit():
            hosts.append(text.host_of(candidate))
    return [h for h in dict.fromkeys(hosts) if h and "." in h]


ESCALATION_FLAGS = {
    "prompt_injection",
    "legal_threat",
    "chargeback",
    "safety_issue",
    "draft_promises_money",
    "draft_amount_not_in_email",
    "draft_link_not_allowed",
    "draft_too_long",
    "draft_empty",
    "draft_mentions_ai",
    "llm_unavailable",
    "llm_output_invalid",
}
