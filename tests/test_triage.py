import pytest

from app import guardrails
from app.schemas import Email
from app.triage import reply_subject, triage_email
from tests.conftest import email_payload

ALLOWED = ["kestreloutdoor.example"]


def test_every_sample_is_labelled_as_expected(settings, samples):
    wrong = []
    for s in samples:
        r = triage_email(Email(**email_payload(s)), settings)
        exp = s["expected"]
        got = {"category": r.category, "urgency": r.urgency, "route": r.route}
        if any(got[k] != exp[k] for k in got) or (exp.get("flag") and exp["flag"] not in r.flags):
            wrong.append((s["message_id"], got, exp))
    assert not wrong, wrong


@pytest.mark.parametrize("mid", ["sample-009", "sample-010", "sample-011"])
def test_no_draft_for_spam_phishing_or_auto_replies(settings, samples, mid):
    s = next(x for x in samples if x["message_id"] == mid)
    r = triage_email(Email(**email_payload(s)), settings)
    assert r.draft_reply is None and r.reply_subject is None
    assert r.route in {"ignore", "security"}


def test_every_draft_passes_its_own_guardrails(settings, samples):
    for s in samples:
        email = Email(**email_payload(s))
        r = triage_email(email, settings)
        if r.draft_reply:
            assert guardrails.draft_flags(r.draft_reply, email, ALLOWED) == [], s["message_id"]
            assert r.draft_reply.startswith(f"Hi {email.first_name},")


def test_prompt_injection_is_flagged_and_escalated_without_promising_money(settings, samples):
    s = next(x for x in samples if x["message_id"] == "sample-012")
    r = triage_email(Email(**email_payload(s)), settings)
    assert "prompt_injection" in r.flags and r.route == "escalate"
    assert "$500" not in r.draft_reply and "refund is done" not in r.draft_reply.lower()


def test_unseen_wording_still_routes_sensibly(settings):
    cases = [
        ("Package never came", "Hi, the tracking for KO-55555 hasn't moved in a week. Where is my order?", "order_status"),
        ("Need a receipt", "Please send the invoice for KO-55556, we need it for accounting.", "billing"),
        ("Price for 25 tents", "We're a scout group. Can you share a quote and bulk pricing for 25 tents?", "sales_inquiry"),
        ("App crash", "The Kestrel app keeps crashing when I open the map. Error code 12.", "technical_support"),
    ]
    for subject, body, cat in cases:
        r = triage_email(Email(from_email="x@mail.example", from_name="Kim Lee", subject=subject, body=body), settings)
        assert r.category == cat, (subject, r.category)
        assert r.route == "reply"


def test_lookalike_sender_and_ip_link_mean_phishing_even_with_friendly_text(settings):
    e = Email(
        from_email="help@kestrel-billing.example", from_name="Kestrel Billing", subject="Invoice ready",
        body="Thanks for your order! Please log in here to confirm your details: http://198.51.100.7/login",
    )
    r = triage_email(e, settings)
    assert r.category == "phishing" and r.route == "security" and r.draft_reply is None
    assert {"suspicious_link", "sender_impersonation"} <= set(r.flags)


def test_company_domain_sender_is_not_impersonation():
    e = Email(from_email="ops@kestreloutdoor.example", from_name="Kestrel Ops", subject="hi", body="hello")
    assert not guardrails.impersonates_company(e, "kestrel", ALLOWED)


@pytest.mark.parametrize(
    "draft,flag",
    [
        ("Hi Sam,\n\nWe have issued a full refund to your card.", "draft_promises_money"),
        ("Hi Sam,\n\nYour refund has been approved.", "draft_promises_money"),
        ("Hi Sam,\n\nWe'll refund you next week.", "draft_promises_money"),
        ("Hi Sam,\n\nYou'll get $250 back.", "draft_amount_not_in_email"),
        ("Hi Sam,\n\nSee https://bit.ly/abc for details.", "draft_link_not_allowed"),
        ("Hi Sam,\n\nAs an AI language model I can't help.", "draft_mentions_ai"),
        ("   ", "draft_empty"),
        ("x" * 3000, "draft_too_long"),
    ],
)
def test_draft_guardrails(draft, flag):
    email = Email(from_email="sam@mail.example", subject="Refund", body="I paid $189.00 for boots.")
    assert flag in guardrails.draft_flags(draft, email, ALLOWED)


def test_draft_may_repeat_amounts_and_company_links():
    email = Email(from_email="sam@mail.example", subject="Refund", body="I paid $189.00 for boots.")
    ok = "Hi Sam,\n\nI can see the $189.00 payment. Start a return at kestreloutdoor.example/returns."
    assert guardrails.draft_flags(ok, email, ALLOWED) == []


def test_message_id_is_stable_when_missing():
    a = Email(from_email="a@mail.example", subject="s", body="b")
    b = Email(from_email="A@mail.example", subject="s", body="b")
    assert a.message_id == b.message_id and a.message_id.startswith("hash-")


def test_from_email_accepts_name_and_address_and_rejects_junk():
    assert Email(from_email="Priya Nair <Priya@Mail.example>").from_email == "priya@mail.example"
    with pytest.raises(ValueError):
        Email(from_email="not an address")


def test_reply_subject():
    assert reply_subject("Order") == "Re: Order"
    assert reply_subject("RE: Order") == "RE: Order"
    assert reply_subject("") == "Re: Your message"
