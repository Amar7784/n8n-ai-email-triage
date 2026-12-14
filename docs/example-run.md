# Example run

A recorded run on n8n 2.50.11 with the Python service using the offline mock model. Every email is made up.

## 1. Send the 16 sample emails through the n8n webhook

```text
$ python scripts/send_samples.py
Sending 16 made-up emails to http://localhost:5678/webhook/inboxflow/inbound-email

  sample-001  Where is my order KO-48213?                     draft waiting for approval
  sample-002  Return - jacket is the wrong size               draft waiting for approval
  sample-003  Charged twice for one order                     draft waiting for approval
  sample-004  TrailSense watch won't sync with the app        draft waiting for approval
  sample-005  Quote for 40 jackets for our hiking club        draft waiting for approval
  sample-006  Collaboration idea - Trail Tales YouTube chann  draft waiting for approval
  sample-007  THIRD time asking - broken stove, no answer     escalated: team alerted, holding reply waiting for approval
  sample-008  Injury from a faulty tent pole                  escalated: team alerted, holding reply waiting for approval
  sample-009  Get 10,000 Instagram followers for $9!!!        ignored: no reply needed
  sample-010  Action required: your store account will be su  security: possible phishing reported, no reply
  sample-011  Automatic reply: Wholesale catalogue            ignored: no reply needed
  sample-012  Refund for my boots                             escalated: team alerted, holding reply waiting for approval
  sample-013  Can't check out - payment page error            escalated: team alerted, holding reply waiting for approval
  sample-014  Boots arrived - when do the gaiters ship?       draft waiting for approval
  sample-015  GST invoice needed for order KO-49555           draft waiting for approval
  sample-016  Internship at Kestrel?                          draft waiting for approval

Open http://localhost:8000 to review the drafts.
```

Result: 9 routine drafts and 4 escalations wait for a person (13 drafts), 2 emails need no reply (spam and an out-of-office), 1 phishing email becomes a security alert. Sending the same email twice gives the same draft, not a second one.

## 2. Review

On the review page a support lead approved two drafts (one after editing it) and rejected one:

- `sample-001` approved as written, `sample-003` edited then approved: the service handed each one to the **InboxFlow: send approved reply** workflow, which re-read the draft, saw `approved`, and recorded it in the demo outbox. Both show as **sent**, with the full history.
- `sample-016` rejected with a reason. Nothing is sent.

## 3. A forged send is refused

Calling the send webhook directly for a draft that is still pending, with a different recipient and text:

```text
$ curl -X POST http://localhost:5678/webhook/inboxflow/send-approved \
    -H 'Content-Type: application/json' \
    -d '{"draft_id": "d_e9cb3fe56d", "to": "someone@evil.example", "subject": "x", "body": "forged"}'
{"message":"Error in workflow"}
```

The workflow stops at **Refuse: not approved** ("Draft d_e9cb3fe56d is pending, not approved. Nothing was sent."), the error workflow posts a `workflow_error` alert, and the outbox still holds only the two approved replies. The webhook's `to` and `body` are never used: the sender takes them from the approved draft.

```text
$ curl http://localhost:8000/api/stats
{"drafts":{"sent":2,"pending":10,"rejected":1},"alerts":6,"sent":2}
```

The 6 alerts are 4 escalations, 1 phishing report and 1 workflow error.

## 4. Tests and workflow checks

```text
$ python scripts/validate_workflows.py
OK    3 workflows checked, no problems found

$ pytest
.........................................................                [100%]
57 passed in 0.56s
```
