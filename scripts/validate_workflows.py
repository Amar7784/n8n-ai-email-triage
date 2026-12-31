"""Static checks for the n8n workflow files, so a broken export fails CI before anyone imports it.

    python scripts/validate_workflows.py            # checks workflows/*.json, exits 1 on problems

Checks: valid JSON and shape, unique node names and ids, every connection points at a real node,
no unconnected nodes, every $('Node') reference exists, no credentials or secrets in the files,
nodes that need accounts ship disabled, nothing in the triage flow can send mail, the Gmail send
step is only reachable through the "Still approved?" check, every webhook passes a token check
before it can call the service or Gmail, webhook paths are unique, the error
workflow exists, and the built-in sample emails match data/sample_emails.json.
"""

from __future__ import annotations

import json
import re
import sys
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_DIR = ROOT / "workflows"
SAMPLES = ROOT / "data" / "sample_emails.json"

NEEDS_ACCOUNT = {
    "n8n-nodes-base.gmail",
    "n8n-nodes-base.gmailTrigger",
    "n8n-nodes-base.emailReadImap",
    "n8n-nodes-base.emailSend",
    "n8n-nodes-base.slack",
}
SENDS_MAIL = {"n8n-nodes-base.emailSend"}
NO_CONNECTIONS_NEEDED = {"n8n-nodes-base.stickyNote"}
TRIGGERS = ("Trigger", "webhook", "manualTrigger")
SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),  # OpenAI style
    re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}"),  # Anthropic style
    re.compile(r"xox[abpr]-[A-Za-z0-9-]{10,}"),  # Slack tokens
    re.compile(r"AIza[0-9A-Za-z_-]{30,}"),  # Google API keys
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{20,}"),
]
TOKEN_HEADER = "x-inboxflow-token"
CALLS_OUT = {"n8n-nodes-base.httpRequest", "n8n-nodes-base.gmail", "n8n-nodes-base.emailSend", "n8n-nodes-base.slack"}
NODE_REF = re.compile(r"""\$\(\s*['"]([^'"]+)['"]\s*\)""")


def is_trigger(node: dict) -> bool:
    return any(t in node["type"] for t in TRIGGERS)


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)


def edges(workflow: dict):
    """Yield (source, output_index, target) for every connection."""
    for src, by_type in workflow.get("connections", {}).items():
        for outputs in by_type.values():
            for index, targets in enumerate(outputs or []):
                for t in targets or []:
                    yield src, index, t.get("node")


def reachable(workflow: dict, start: str, blocked: set[tuple[str, int]] = frozenset()) -> set[str]:
    seen, queue = {start}, deque([start])
    while queue:
        cur = queue.popleft()
        for src, index, target in edges(workflow):
            if src == cur and (src, index) not in blocked and target not in seen:
                seen.add(target)
                queue.append(target)
    return seen


def check_workflow(path: Path, workflow: dict) -> list[str]:
    errors: list[str] = []
    err = lambda msg: errors.append(f"{path.name}: {msg}")  # noqa: E731

    for key in ("name", "nodes", "connections"):
        if key not in workflow:
            err(f"missing top-level key '{key}'")
    if errors:
        return errors

    nodes = workflow["nodes"]
    names = [n.get("name") for n in nodes]
    ids = [n.get("id") for n in nodes]
    by_name = {n["name"]: n for n in nodes}
    for label, values in (("name", names), ("id", ids)):
        dupes = {v for v in values if values.count(v) > 1}
        if dupes:
            err(f"duplicate node {label}s: {sorted(dupes)}")
    for n in nodes:
        for key in ("name", "type", "typeVersion", "position", "parameters"):
            if key not in n:
                err(f"node '{n.get('name')}' is missing '{key}'")

    connected = set()
    for src, _, target in edges(workflow):
        if src not in by_name:
            err(f"connection from unknown node '{src}'")
        if target not in by_name:
            err(f"connection from '{src}' to unknown node '{target}'")
        connected.update({src, target})
    for n in nodes:
        if n["type"] not in NO_CONNECTIONS_NEEDED and n["name"] not in connected:
            err(f"node '{n['name']}' is not connected to anything")

    for n in nodes:
        for text in strings(n.get("parameters", {})):
            for ref in NODE_REF.findall(text):
                if ref not in by_name:
                    err(f"node '{n['name']}' refers to missing node $('{ref}')")
            for pat in SECRET_PATTERNS:
                if pat.search(text):
                    err(f"node '{n['name']}' looks like it contains a secret")
        if n.get("credentials"):
            err(f"node '{n['name']}' ships with credentials attached; leave them empty")
        if n["type"] in NEEDS_ACCOUNT and not n.get("disabled"):
            err(f"node '{n['name']}' needs an account and must ship disabled")
        if n["type"] == "n8n-nodes-base.httpRequest":
            url = n["parameters"].get("url", "")
            if "$('Settings')" not in url:
                err(f"HTTP node '{n['name']}' should build its URL from the Settings node")

    # A webhook is open to anyone who can reach n8n, so nothing may call out before the token check passes.
    checks = {
        n["name"]
        for n in nodes
        if n["type"] == "n8n-nodes-base.if" and any(TOKEN_HEADER in t for t in strings(n.get("parameters", {})))
    }
    for hook in (n for n in nodes if n["type"] == "n8n-nodes-base.webhook"):
        after = reachable(workflow, hook["name"], blocked={(c, 0) for c in checks})
        bad = sorted(n["name"] for n in nodes if n["name"] in after and n["type"] in CALLS_OUT)
        if bad:
            err(f"webhook '{hook['name']}' reaches {bad} without passing an {TOKEN_HEADER} check")

    triggers = [n for n in nodes if is_trigger(n)]
    if not triggers and workflow["nodes"]:
        err("workflow has no trigger")
    for t in triggers:
        if t["name"] in {tgt for _, _, tgt in edges(workflow)}:
            err(f"trigger '{t['name']}' has an incoming connection")
    return errors


def check_project(workflows: dict[str, dict]) -> list[str]:
    errors: list[str] = []
    ids = {w.get("id") for w in workflows.values()}
    paths: dict[str, str] = {}
    webhook_ids: dict[str, str] = {}
    for fname, w in workflows.items():
        error_wf = w.get("settings", {}).get("errorWorkflow")
        if error_wf and error_wf not in ids:
            errors.append(f"{fname}: errorWorkflow '{error_wf}' is not one of the shipped workflows")
        for n in w["nodes"]:
            if n["type"] == "n8n-nodes-base.webhook":
                p = n["parameters"].get("path")
                if p in paths:
                    errors.append(f"{fname}: webhook path '{p}' is also used in {paths[p]}")
                paths[p] = fname
                wid = n.get("webhookId")
                if not wid:
                    errors.append(f"{fname}: webhook '{n['name']}' has no webhookId")
                elif wid in webhook_ids:
                    errors.append(f"{fname}: webhookId of '{n['name']}' is also used in {webhook_ids[wid]}")
                else:
                    webhook_ids[wid] = fname

    triage = workflows.get("inboxflow-triage.json")
    if triage is None:
        errors.append("inboxflow-triage.json is missing")
    else:
        for n in triage["nodes"]:
            op = str(n["parameters"].get("operation", ""))
            if n["type"] in SENDS_MAIL or (n["type"] == "n8n-nodes-base.gmail" and op in {"send", "reply"}):
                errors.append(f"inboxflow-triage.json: node '{n['name']}' can send mail; the triage flow only drafts")
        errors += check_samples(triage)

    sender = workflows.get("inboxflow-send-approved.json")
    if sender is None:
        errors.append("inboxflow-send-approved.json is missing")
    else:
        names = {n["name"] for n in sender["nodes"]}
        if "Still approved?" not in names:
            errors.append("inboxflow-send-approved.json: the 'Still approved?' check is missing")
        else:
            starts = [n["name"] for n in sender["nodes"] if is_trigger(n)]
            # With the check's true output (index 0) cut, nothing that sends or records a send may be reachable.
            for start in starts:
                after = reachable(sender, start, blocked={("Still approved?", 0)})
                bad = {
                    n["name"]
                    for n in sender["nodes"]
                    if n["name"] in after
                    and (n["type"] == "n8n-nodes-base.gmail" or "/api/outbox" in n["parameters"].get("url", ""))
                }
                if bad:
                    errors.append(f"inboxflow-send-approved.json: {sorted(bad)} can run without passing 'Still approved?'")
    return errors


def check_samples(triage: dict) -> list[str]:
    node = next((n for n in triage["nodes"] if n["name"] == "Sample emails (made up)"), None)
    if node is None:
        return ["inboxflow-triage.json: 'Sample emails (made up)' node is missing"]
    try:
        inline = json.loads(node["parameters"]["jsonOutput"])["emails"]
    except (KeyError, json.JSONDecodeError) as exc:
        return [f"inboxflow-triage.json: sample emails are not valid JSON ({exc})"]
    # The workflow copy drops the answer key and tags each email with source "sample".
    expected = [
        {k: v for k, v in e.items() if k != "expected"} | {"source": "sample"}
        for e in json.loads(SAMPLES.read_text(encoding="utf-8"))["emails"]
    ]
    if inline != expected:
        return ["inboxflow-triage.json: built-in sample emails differ from data/sample_emails.json"]
    return []


def validate(directory: Path = WORKFLOW_DIR) -> list[str]:
    workflows: dict[str, dict] = {}
    errors: list[str] = []
    files = sorted(directory.glob("*.json"))
    if not files:
        return [f"no workflow files in {directory}"]
    for path in files:
        try:
            workflows[path.name] = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"{path.name}: not valid JSON ({exc})")
            continue
        errors += check_workflow(path, workflows[path.name])
    return errors + check_project(workflows)


def main() -> int:
    directory = Path(sys.argv[1]) if len(sys.argv) > 1 else WORKFLOW_DIR
    errors = validate(directory)
    for e in errors:
        print(f"FAIL  {e}")
    if errors:
        return 1
    count = len(list(directory.glob("*.json")))
    print(f"OK    {count} workflows checked, no problems found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
