import httpx

from app.config import get_settings
from app.main import app
from tests.conftest import email_payload


def triage_and_queue(client, sample):
    email = email_payload(sample)
    triage = client.post("/api/triage", json=email).json()
    return client.post("/api/drafts", json={"email": email, "triage": triage})


def first(samples, mid):
    return next(s for s in samples if s["message_id"] == mid)


def test_health_and_review_page(client):
    assert client.get("/api/health").json() == {"status": "ok", "provider": "mock", "auth": False}
    assert "InboxFlow" in client.get("/").text


def test_samples_hide_expected_labels(client):
    data = client.get("/api/samples").json()
    assert data["count"] == 16 and all("expected" not in e for e in data["emails"])


def test_triage_endpoint(client, samples):
    r = client.post("/api/triage", json=email_payload(first(samples, "sample-003"))).json()
    assert (r["category"], r["urgency"], r["route"]) == ("billing", "high", "reply")
    assert r["entities"]["order_ids"] == ["KO-49102"] and r["entities"]["amounts"] == ["$189.00"]


def test_triage_rejects_bad_email(client):
    assert client.post("/api/triage", json={"from_email": "nope", "body": "x"}).status_code == 422


def test_queue_is_idempotent_per_message_id(client, samples):
    a = triage_and_queue(client, first(samples, "sample-001"))
    b = triage_and_queue(client, first(samples, "sample-001"))
    assert a.status_code == 201 and a.json()["created"] is True
    assert b.json()["created"] is False and b.json()["draft"]["id"] == a.json()["draft"]["id"]
    assert client.get("/api/drafts").json()["count"] == 1


def test_queue_refuses_emails_without_a_draft(client, samples):
    assert triage_and_queue(client, first(samples, "sample-010")).status_code == 422


def test_queue_puts_escalations_and_urgent_first(client, samples):
    for mid in ("sample-015", "sample-001", "sample-007"):
        triage_and_queue(client, first(samples, mid))
    order = [d["message_id"] for d in client.get("/api/drafts?status=pending").json()["drafts"]]
    assert order == ["sample-007", "sample-001", "sample-015"]


def test_approve_without_send_webhook_keeps_it_approved(client, samples):
    d = triage_and_queue(client, first(samples, "sample-001")).json()["draft"]
    r = client.post(f"/api/drafts/{d['id']}/approve", json={"reviewer": "Jordan"}).json()
    assert r["handed_off"] is False and r["draft"]["status"] == "approved"
    assert client.post(f"/api/drafts/{d['id']}/approve", json={"reviewer": "Jordan"}).status_code == 409


def test_approve_with_edit_hands_off_to_n8n(client, samples, settings, monkeypatch):
    calls = []

    def fake_post(url, json, timeout, headers=None):
        calls.append((url, json, headers))
        return httpx.Response(200, request=httpx.Request("POST", url))

    monkeypatch.setattr("app.main.httpx.post", fake_post)
    app.dependency_overrides[get_settings] = lambda: settings.model_copy(update={"send_webhook_url": "http://n8n/webhook/x"})
    d = triage_and_queue(client, first(samples, "sample-002")).json()["draft"]
    r = client.post(f"/api/drafts/{d['id']}/approve", json={"reviewer": "Jordan", "edited_reply": "Hi Tom, edited."}).json()
    assert r["handed_off"] is True
    assert calls[0][1]["body"] == "Hi Tom, edited." and calls[0][1]["approved_by"] == "Jordan"
    assert r["draft"]["original_reply"].startswith("Hi Tom,") and r["draft"]["reply"] == "Hi Tom, edited."

    assert calls[0][2] == {}


def test_hand_off_sends_the_webhook_token(client, samples, settings, monkeypatch):
    calls = []

    def fake_post(url, json, timeout, headers=None):
        calls.append(headers)
        return httpx.Response(200, request=httpx.Request("POST", url))

    monkeypatch.setattr("app.main.httpx.post", fake_post)
    update = {"send_webhook_url": "http://n8n/webhook/x", "webhook_token": "t" * 32}
    app.dependency_overrides[get_settings] = lambda: settings.model_copy(update=update)
    d = triage_and_queue(client, first(samples, "sample-002")).json()["draft"]
    assert client.post(f"/api/drafts/{d['id']}/approve", json={"reviewer": "Jordan"}).json()["handed_off"] is True
    assert calls == [{"X-InboxFlow-Token": "t" * 32}]

def test_failed_hand_off_is_recorded_and_can_be_retried(client, samples, settings, monkeypatch):
    def down(url, json, timeout, headers=None):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr("app.main.httpx.post", down)
    app.dependency_overrides[get_settings] = lambda: settings.model_copy(update={"send_webhook_url": "http://n8n/webhook/x"})
    d = triage_and_queue(client, first(samples, "sample-004")).json()["draft"]
    r = client.post(f"/api/drafts/{d['id']}/approve", json={"reviewer": "Jordan"}).json()
    assert r["handed_off"] is False and r["draft"]["send_error"] == "ConnectError"
    monkeypatch.setattr("app.main.httpx.post", lambda url, json, timeout, headers=None: httpx.Response(200, request=httpx.Request("POST", url)))
    assert client.post(f"/api/drafts/{d['id']}/send").json()["handed_off"] is True


def test_reject(client, samples):
    d = triage_and_queue(client, first(samples, "sample-016")).json()["draft"]
    r = client.post(f"/api/drafts/{d['id']}/reject", json={"reviewer": "Jordan", "reason": "HR handles this"}).json()
    assert r["draft"]["status"] == "rejected" and r["draft"]["reject_reason"] == "HR handles this"
    assert client.post(f"/api/drafts/{d['id']}/send").status_code == 409


def test_outbox_only_sends_approved_text_to_the_approved_recipient(client, samples):
    d = triage_and_queue(client, first(samples, "sample-005")).json()["draft"]
    msg = {"draft_id": d["id"], "to": d["to"], "subject": d["subject"], "body": d["reply"]}
    assert client.post("/api/outbox", json=msg).status_code == 409  # still pending
    client.post(f"/api/drafts/{d['id']}/approve", json={"reviewer": "Jordan"})
    assert client.post("/api/outbox", json={**msg, "to": "attacker@evil.example"}).status_code == 409
    assert client.post("/api/outbox", json={**msg, "body": "something else"}).status_code == 409
    assert client.post("/api/outbox", json=msg).status_code == 201
    assert client.post("/api/outbox", json=msg).status_code == 409  # not twice
    assert client.get(f"/api/drafts/{d['id']}").json()["status"] == "sent"
    assert client.get("/api/outbox").json()["count"] == 1


def test_real_send_must_carry_provider_id(client, samples):
    d = triage_and_queue(client, first(samples, "sample-006")).json()["draft"]
    client.post(f"/api/drafts/{d['id']}/approve", json={"reviewer": "Jordan"})
    msg = {"draft_id": d["id"], "to": d["to"], "subject": d["subject"], "body": d["reply"], "sent_by": "gmail"}
    assert client.post("/api/outbox", json=msg).status_code == 422  # a disabled Gmail node can't mark it sent
    assert client.post("/api/outbox", json={**msg, "provider_message_id": "18c2f"}).status_code == 201


def test_alerts_dedupe_per_message_and_kind(client):
    a = {"kind": "escalation", "title": "Escalated: x", "message_id": "m1"}
    assert client.post("/api/alerts", json=a).json()["created"] is True
    assert client.post("/api/alerts", json=a).json()["created"] is False
    assert client.post("/api/alerts", json={**a, "kind": "security"}).json()["created"] is True
    assert client.get("/api/alerts").json()["count"] == 2


def test_state_survives_restart(client, samples, settings):
    triage_and_queue(client, first(samples, "sample-001"))
    from app.store import Store

    assert len(Store(settings.state_file).list_drafts()) == 1


def test_bearer_token(client, settings):
    app.dependency_overrides[get_settings] = lambda: settings.model_copy(update={"service_token": "s3cret"})
    assert client.get("/api/health").status_code == 200  # health stays open for Docker
    assert client.get("/api/drafts").status_code == 401
    assert client.get("/api/drafts", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/drafts", headers={"Authorization": "Bearer s3cret"}).status_code == 200


def test_stats_and_reset(client, samples):
    triage_and_queue(client, first(samples, "sample-001"))
    assert client.get("/api/stats").json()["drafts"] == {"pending": 1}
    client.post("/api/reset")
    assert client.get("/api/stats").json() == {"drafts": {}, "alerts": 0, "sent": 0}
