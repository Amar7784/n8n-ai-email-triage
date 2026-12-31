"""Send the made-up sample emails through the n8n webhook and print what happened to each.

    python scripts/send_samples.py                       # via n8n (needs the workflow active)
    python scripts/send_samples.py --n8n http://localhost:5678
    python scripts/send_samples.py --only sample-012     # one email
    python scripts/send_samples.py --token "$WEBHOOK_TOKEN"  # if the workflow's webhookToken is set

Standard library only, so it runs without installing anything.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def post(url: str, payload: dict, token: str = "") -> dict:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-InboxFlow-Token"] = token
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read() or b"{}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--n8n", default="http://localhost:5678", help="n8n base URL")
    ap.add_argument("--path", default="/webhook/inboxflow/inbound-email", help="webhook path (use /webhook-test/... while testing in the editor)")
    ap.add_argument("--only", help="send just this message_id")
    ap.add_argument("--token", default=os.environ.get("WEBHOOK_TOKEN", ""), help="X-InboxFlow-Token value (default: $WEBHOOK_TOKEN)")
    args = ap.parse_args()

    emails = json.loads((ROOT / "data" / "sample_emails.json").read_text(encoding="utf-8"))["emails"]
    if args.only:
        emails = [e for e in emails if e["message_id"] == args.only]
    url = args.n8n.rstrip("/") + args.path
    print(f"Sending {len(emails)} made-up emails to {url}\n")
    for e in emails:
        payload = {k: v for k, v in e.items() if k != "expected"}
        try:
            res = post(url, payload, args.token)
        except urllib.error.HTTPError as err:
            print(f"  {e['message_id']}: HTTP {err.code} {err.read()[:200]!r}")
            continue
        except urllib.error.URLError as err:
            print(f"Could not reach n8n at {url}: {err.reason}. Is it running and the workflow active?")
            return 1
        print(f"  {e['message_id']}  {e['subject'][:46]:46}  {res.get('outcome', res)}")
    print("\nOpen http://localhost:8000 to review the drafts.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
