"""The shipped workflows pass the checks, and each check catches the mistake it is meant to."""

import copy
import json
import shutil

import pytest

from scripts import validate_workflows as vw


def test_shipped_workflows_pass():
    assert vw.validate() == []


@pytest.fixture
def broken(tmp_path, monkeypatch):
    """Copy the workflows to a temp dir and let a test edit one before validating."""
    for f in vw.WORKFLOW_DIR.glob("*.json"):
        shutil.copy(f, tmp_path / f.name)

    def edit(name, change):
        path = tmp_path / name
        data = json.loads(path.read_text())
        change(data)
        path.write_text(json.dumps(data))
        return vw.validate(tmp_path)

    return edit


def node(wf, name):
    return next(n for n in wf["nodes"] if n["name"] == name)


def test_catches_connection_to_missing_node(broken):
    def change(wf):
        wf["connections"]["Settings"]["main"][0][0]["node"] = "Nope"

    assert any("unknown node 'Nope'" in e for e in broken("inboxflow-triage.json", change))


def test_catches_missing_node_reference(broken):
    def change(wf):
        node(wf, "AI triage")["parameters"]["url"] = "={{ $('Config').item.json.serviceUrl }}/api/triage"

    assert any("$('Config')" in e for e in broken("inboxflow-triage.json", change))


def test_catches_enabled_gmail_node(broken):
    def change(wf):
        node(wf, "Save as Gmail draft (optional)")["disabled"] = False

    assert any("must ship disabled" in e for e in broken("inboxflow-triage.json", change))


def test_catches_attached_credentials_and_secrets(broken):
    def change(wf):
        n = node(wf, "AI triage")
        n["credentials"] = {"httpHeaderAuth": {"id": "1", "name": "mine"}}
        n["parameters"]["jsonBody"] = "sk-abcdefghijklmnopqrstuvwxyz123456"

    errors = broken("inboxflow-triage.json", change)
    assert any("credentials attached" in e for e in errors) and any("secret" in e for e in errors)


def test_catches_send_that_skips_the_approval_check(broken):
    def change(wf):
        wf["connections"]["Fetch approved draft"]["main"][0].append({"node": "Record in demo outbox", "type": "main", "index": 0})

    assert any("without passing 'Still approved?'" in e for e in broken("inboxflow-send-approved.json", change))


def test_catches_send_node_in_triage_flow(broken):
    def change(wf):
        n = copy.deepcopy(node(wf, "Save as Gmail draft (optional)"))
        n["parameters"]["operation"] = "reply"
        n["name"], n["id"] = "Reply now", "x-reply-now"
        wf["nodes"].append(n)
        wf["connections"]["Done: waiting for approval"] = {"main": [[{"node": "Reply now", "type": "main", "index": 0}]]}

    assert any("can send mail" in e for e in broken("inboxflow-triage.json", change))


def test_catches_orphan_node_and_sample_drift(broken):
    def change(wf):
        wf["nodes"].append({"id": "x", "name": "Lonely", "type": "n8n-nodes-base.set", "typeVersion": 3.4, "position": [0, 0], "parameters": {}})
        s = node(wf, "Sample emails (made up)")
        data = json.loads(s["parameters"]["jsonOutput"])
        data["emails"][0]["subject"] = "changed"
        s["parameters"]["jsonOutput"] = json.dumps(data)

    errors = broken("inboxflow-triage.json", change)
    assert any("'Lonely' is not connected" in e for e in errors)
    assert any("differ from data/sample_emails.json" in e for e in errors)


def test_catches_unknown_error_workflow_and_duplicate_webhook(broken):
    def change(wf):
        wf["settings"]["errorWorkflow"] = "missing"
        node(wf, "Approved reply webhook")["parameters"]["path"] = "inboxflow/inbound-email"

    errors = broken("inboxflow-send-approved.json", change)
    assert any("errorWorkflow 'missing'" in e for e in errors)
    assert any("webhook path 'inboxflow/inbound-email'" in e for e in errors)


@pytest.mark.parametrize(
    ("name", "hook", "first"),
    [
        ("inboxflow-triage.json", "Inbound email webhook", "Map webhook email"),
        ("inboxflow-send-approved.json", "Settings", "Fetch approved draft"),
    ],
)
def test_catches_webhook_without_token_check(broken, name, hook, first):
    def change(wf):
        wf["connections"][hook] = {"main": [[{"node": first, "type": "main", "index": 0}]]}

    assert any("without passing an x-inboxflow-token check" in e for e in broken(name, change))


def test_token_check_refuses_on_its_false_branch():
    for name in ("inboxflow-triage.json", "inboxflow-send-approved.json"):
        wf = json.loads((vw.WORKFLOW_DIR / name).read_text())
        out = wf["connections"]["Webhook token OK?"]["main"]
        assert node(wf, out[1][0]["node"])["type"] == "n8n-nodes-base.stopAndError"
        expr = node(wf, "Webhook token OK?")["parameters"]["conditions"]["conditions"][0]["leftValue"]
        assert "x-inboxflow-token" in expr and "!$json.webhookToken" in expr
