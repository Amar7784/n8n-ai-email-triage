"""The offline 'mock' model: a keyword classifier and reply templates.

It lets the workflow, the API and the tests run with no API key and no network. It is not
meant to rival an LLM: set LLM_PROVIDER to openai or anthropic for real classification
and model-written replies. Routing and guardrails are the same either way.
"""

import re

from . import text
from .schemas import Email, LLMTriage

KEYWORDS: dict[str, list[tuple[str, float]]] = {
    "refund_request": [
        (r"\brefund", 2.5), (r"\breturn(?:ing)?\b", 1.5), (r"money back", 2.5), (r"send it back", 1.5),
        (r"\bexchange\b", 1.0), (r"wrong size", 1.0),
    ],
    "billing": [
        (r"charged? (?:me )?twice", 3.0), (r"double charge", 3.0), (r"two charges", 3.0), (r"\bcharges?\b", 1.0),
        (r"\binvoice", 2.5), (r"\bgst\b", 1.5), (r"\breceipt", 1.5), (r"\bbilling\b", 1.5), (r"card statement", 1.5),
        (r"overcharg", 2.5), (r"\bpayment\b", 0.5),
    ],
    "order_status": [
        (r"where is my (?:order|parcel|package)", 3.0), (r"\btracking\b", 2.0), (r"\bshipped\b", 1.5),
        (r"\bship\b", 1.0), (r"\bdelivery\b", 1.0), (r"when (?:will|do) (?:it|they|you)", 1.0),
        (r"haven't shipped|has not shipped|not shipped", 2.0), (r"\barrived\b", 0.5), (r"label created", 1.5),
    ],
    "technical_support": [
        (r"won't (?:sync|connect|work|load|open)", 2.5), (r"\bnot working\b", 2.0), (r"\berror\b", 2.0),
        (r"\bsync", 1.5), (r"\bapp\b", 1.0), (r"\bbluetooth\b", 1.0), (r"\bcrash", 2.0), (r"can'?t (?:log ?in|sign in|check ?out)", 2.5),
        (r"check ?out fails|checkout fails", 2.0), (r"\bbug\b", 2.0), (r"\bfails?\b", 1.0),
    ],
    "sales_inquiry": [
        (r"\bquote\b", 2.5), (r"\bbulk\b", 2.5), (r"\bwholesale\b", 2.0), (r"\bpricing\b", 1.5), (r"team discount|\bdiscount\b", 1.0),
        (r"price list", 2.0), (r"\bcorporate order", 2.0),
    ],
    "partnership": [
        (r"\bcollab(?:oration)?\b", 2.5), (r"\bpartnership\b", 2.5), (r"\bsponsor", 2.5), (r"\baffiliate\b", 2.0),
        (r"\binfluencer\b", 2.0), (r"\byoutube\b", 1.0), (r"subscribers", 1.0),
    ],
    "complaint": [
        (r"\bunacceptable\b", 3.0), (r"third time|second time|again and again", 2.5), (r"nobody has replied|no answer|no reply", 2.0),
        (r"\bterrible\b|\bworst\b|\bawful\b|\bridiculous\b", 2.5), (r"\bdisappointed\b|\bfurious\b|\bangry\b", 2.0),
        (r"\blawyer|\bchargeback|\binjur|\bstitches\b", 3.0), (r"\bcompensation\b", 1.5), (r"\bsnapped\b|\bfaulty\b", 1.0),
    ],
    "spam": [
        (r"\bfollowers\b", 2.0), (r"go viral", 2.0), (r"limited time offer", 2.0), (r"click here", 1.5), (r"buy now", 1.5),
        (r"\bseo services\b", 2.0), (r"\bcrypto\b", 1.5), (r"!!!", 1.5), (r"\bboost your\b", 1.5), (r"\bguaranteed\b", 1.0),
    ],
}

AUTO_REPLY_PATTERNS = [
    r"^(?:automatic reply|auto(?:-| )?reply|out of (?:the )?office)",
    r"\bi am (?:currently )?out of (?:the )?office\b",
    r"\bi'm (?:currently )?out of (?:the )?office\b",
    r"\bon (?:annual )?leave until\b",
]
TIME_PRESSURE = [r"\basap\b", r"\burgent(?:ly)?\b", r"\bimmediately\b", r"\bemergency\b", r"right away", r"\btoday\b", r"\btomorrow\b", r"\btonight\b"]
POSITIVE = [r"thank you|thanks", r"\bgreat\b|\bawesome\b|\blove\b|\bexcellent\b|\bperfect\b"]
NEGATIVE = [r"\bunacceptable\b", r"\bterrible\b|\bworst\b|\bawful\b|\bridiculous\b", r"\bdisappointed\b|\bfurious\b|\bangry\b",
            r"\blawyer|\bchargeback", r"third time|nobody has replied|no answer"]


def classify(email: Email, flags: list[str]) -> LLMTriage:
    subject = text.normalise(email.subject)
    full = text.normalise(f"{email.subject}\n{email.body}")
    category, confidence = _category(email, subject, full, flags)
    sentiment = _sentiment(full)
    urgency = _urgency(category, sentiment, full, flags)
    return LLMTriage(
        category=category,
        urgency=urgency,
        sentiment=sentiment,
        summary=summarise(email, category),
        order_ids=text.order_ids(email.subject + " " + email.body),
        draft_reply=None,
        confidence=confidence,
    )


def _category(email: Email, subject: str, full: str, flags: list[str]) -> tuple[str, float]:
    auto = email.headers.get("Auto-Submitted", email.headers.get("auto-submitted", "")).lower()
    if (auto and auto != "no") or text.count_hits(subject, AUTO_REPLY_PATTERNS) or text.count_hits(full, AUTO_REPLY_PATTERNS[1:]):
        return "auto_reply", 0.95

    phishing_signals = sum(f in flags for f in ("suspicious_link", "sender_impersonation", "asks_for_credentials"))
    if phishing_signals >= 2:
        return "phishing", min(0.6 + 0.15 * phishing_signals, 0.95)

    scores = {cat: sum(w for pat, w in pats if re.search(pat, full)) for cat, pats in KEYWORDS.items()}
    if scores["spam"] >= 3.0 and scores["spam"] > max(v for k, v in scores.items() if k != "spam"):
        return "spam", min(0.5 + scores["spam"] / 10, 0.95)
    # A clear complaint beats the topic it is about: the stove is broken, but the problem is the silence.
    if scores["complaint"] >= 4.0:
        return "complaint", min(0.5 + scores["complaint"] / 12, 0.95)

    scores.pop("spam")
    scores.pop("complaint")
    best = max(scores, key=lambda k: scores[k])
    ranked = sorted(scores.values(), reverse=True)
    if ranked[0] < 1.5:
        return "other", 0.5
    margin = ranked[0] - ranked[1]
    return best, round(min(0.5 + margin / 10 + ranked[0] / 40, 0.95), 2)


def _sentiment(full: str) -> str:
    if text.count_hits(full, NEGATIVE):
        return "negative"
    if text.count_hits(full, POSITIVE) and "!" in full:
        return "positive"
    return "neutral"


def _urgency(category: str, sentiment: str, full: str, flags: list[str]) -> str:
    if category in {"spam", "auto_reply"}:
        return "low"
    if {"legal_threat", "chargeback", "safety_issue"} & set(flags):
        return "urgent"
    pressure = text.count_hits(full, TIME_PRESSURE)
    if pressure >= 2:
        return "urgent"
    if category == "phishing":
        return "high"
    if category == "billing" and text.count_hits(full, [r"twice", r"double", r"two charges", r"overcharg", r"wrong (?:charge|amount)"]):
        return "high"
    if pressure == 1 or sentiment == "negative":
        return "high"
    if category in {"spam", "auto_reply", "partnership", "other"}:
        return "low"
    if sentiment == "positive":
        return "low"
    if category == "billing" and text.count_hits(full, [r"\binvoice", r"\breceipt"]):
        return "low"
    return "normal"


def summarise(email: Email, category: str) -> str:
    who = email.from_name or email.from_email
    orders = text.order_ids(email.subject + " " + email.body)
    on = f" (order {', '.join(orders)})" if orders else ""
    what = {
        "order_status": "asks when their order will arrive",
        "refund_request": "wants to return an item and get a refund",
        "billing": "has a billing question",
        "technical_support": "reports a technical problem",
        "sales_inquiry": "asks for a quote or pricing",
        "partnership": "proposes a partnership",
        "complaint": "is complaining and wants it handled",
        "spam": "sent unsolicited marketing",
        "phishing": "sent a likely phishing email",
        "auto_reply": "sent an automatic reply",
        "other": "sent a general enquiry",
    }[category]
    subject = email.subject.strip()
    return f"{who} {what}{on}: \"{subject[:80]}\"" if subject else f"{who} {what}{on}."


# ---- reply templates -------------------------------------------------------------------

def draft(email: Email, category: str, route: str, company: str, signature: str) -> str | None:
    if category in {"spam", "phishing", "auto_reply"}:
        return None
    greeting = f"Hi {email.first_name}," if email.first_name else "Hello,"
    orders = text.order_ids(email.subject + " " + email.body)
    order = orders[0] if orders else "your order"

    if route == "escalate":
        body = (
            "Thank you for writing to us, and I'm sorry for the trouble. I've passed your message to a senior "
            "member of our team, who will look into it personally and reply to you directly."
        )
        if category == "refund_request":
            body += (
                " Refunds are approved by our billing team, so they will confirm what happens next. You can start a "
                "return any time at kestreloutdoor.example/returns."
            )
        return _wrap(greeting, body, signature)

    bodies = {
        "order_status": (
            f"Thanks for checking on {order}. Orders ship within 2 business days, and the tracking link is emailed "
            "as soon as the courier picks the parcel up. You can also see it on your order page at "
            "kestreloutdoor.example/orders. I'm checking with our warehouse and will update you."
        ),
        "refund_request": (
            f"Sorry the item from {order} didn't work out. Unused items can be returned within 30 days of delivery: "
            "start the return at kestreloutdoor.example/returns and we'll send a prepaid label. Once the item is "
            "back with us, our billing team handles the refund to your original payment method."
        ),
        "billing": (
            f"Thanks for letting us know about {order}. I've asked our billing team to check the payment and they "
            "will get back to you within 1 business day."
            if not text.count_hits(text.normalise(email.body), [r"\binvoice", r"\breceipt"])
            else f"You can download the GST invoice for {order} from your order page at kestreloutdoor.example/orders. "
            "If you need the company name added, I've asked our billing team to send an updated copy."
        ),
        "technical_support": (
            "Sorry about that. Could you try this first: update the Kestrel app, then go to Settings > Devices > "
            "Forget device and pair it again? If it still doesn't work, reply with the device's serial number and "
            "a screenshot of the error, and we'll dig in."
        ),
        "sales_inquiry": (
            "Thanks for thinking of us. For orders of 10 items or more our sales team prepares a quote, usually within "
            "2 business days. Could you confirm the sizes, colours and the logo file you'd like to use?"
        ),
        "partnership": (
            f"Thanks for reaching out about working together. I've shared your note with the team at {company} "
            "that looks after partnerships, and they will reply if it's a fit for this season."
        ),
        "complaint": (
            "I'm sorry about your experience. I've shared your message with our customer care lead, who will look "
            "into it and reply to you directly."
        ),
        "other": (
            f"Thanks for your message. I've passed it to the right person at {company}, and they'll get back to you."
        ),
    }
    return _wrap(greeting, bodies[category], signature)


def _wrap(greeting: str, body: str, signature: str) -> str:
    return f"{greeting}\n\n{body}\n\nBest regards,\n{signature}"
