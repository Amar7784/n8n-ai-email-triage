"""The approval queue, alerts and the demo outbox, kept in one JSON file.

Good enough for a demo and a single replica. For production, swap this class for Postgres
(the n8n Postgres node or SQLAlchemy) with the same methods.
"""

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .schemas import AlertRequest, Email, OutboxRequest, TriageResult


class NotFound(KeyError):
    pass


class Conflict(RuntimeError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._data = {"drafts": [], "alerts": [], "outbox": []}
        if path.exists():
            self._data.update(json.loads(path.read_text(encoding="utf-8")))

    # -- persistence ---------------------------------------------------------------------
    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)  # atomic on the same file system

    def reset(self) -> None:
        with self._lock:
            self._data = {"drafts": [], "alerts": [], "outbox": []}
            self._save()

    # -- drafts --------------------------------------------------------------------------
    def add_draft(self, email: Email, triage: TriageResult) -> tuple[dict, bool]:
        """Queue a draft. Returns (draft, created). The same message_id twice returns the first one,
        so an n8n retry or a re-polled inbox can't queue a second reply."""
        if triage.draft_reply is None:
            raise Conflict("this email has no draft reply (spam, phishing or an automatic reply)")
        if triage.message_id != email.message_id:
            raise Conflict("triage.message_id does not match email.message_id")
        with self._lock:
            for d in self._data["drafts"]:
                if d["message_id"] == email.message_id:
                    return d, False
            draft = {
                "id": "d_" + uuid.uuid4().hex[:10],
                "message_id": email.message_id,
                "thread_id": email.thread_id,
                "status": "pending",
                "to": email.from_email,
                "to_name": email.from_name,
                "subject": triage.reply_subject,
                "reply": triage.draft_reply,
                "email": email.model_dump(),
                "triage": triage.model_dump(),
                "created_at": now(),
                "history": [{"at": now(), "event": "queued", "by": "n8n"}],
            }
            self._data["drafts"].append(draft)
            self._save()
            return draft, True

    def list_drafts(self, status: str | None = None) -> list[dict]:
        with self._lock:
            items = [d for d in self._data["drafts"] if status in (None, "", d["status"])]
        return sorted(items, key=_sort_key)

    def get_draft(self, draft_id: str) -> dict:
        with self._lock:
            return dict(self._find(draft_id))

    def _find(self, draft_id: str) -> dict:
        for d in self._data["drafts"]:
            if d["id"] == draft_id:
                return d
        raise NotFound(draft_id)

    def approve(self, draft_id: str, reviewer: str, edited_reply: str | None) -> dict:
        with self._lock:
            d = self._find(draft_id)
            if d["status"] != "pending":
                raise Conflict(f"draft is already {d['status']}")
            if edited_reply is not None and edited_reply.strip() and edited_reply != d["reply"]:
                d["original_reply"] = d["reply"]
                d["reply"] = edited_reply
                d["history"].append({"at": now(), "event": "edited", "by": reviewer})
            d["status"] = "approved"
            d["reviewed_by"] = reviewer
            d["reviewed_at"] = now()
            d["history"].append({"at": now(), "event": "approved", "by": reviewer})
            self._save()
            return dict(d)

    def reject(self, draft_id: str, reviewer: str, reason: str) -> dict:
        with self._lock:
            d = self._find(draft_id)
            if d["status"] != "pending":
                raise Conflict(f"draft is already {d['status']}")
            d["status"] = "rejected"
            d["reviewed_by"] = reviewer
            d["reviewed_at"] = now()
            d["reject_reason"] = reason
            d["history"].append({"at": now(), "event": "rejected", "by": reviewer, "reason": reason})
            self._save()
            return dict(d)

    def record_handoff(self, draft_id: str, ok: bool, detail: str) -> dict:
        with self._lock:
            d = self._find(draft_id)
            event = "handed_to_n8n" if ok else "handoff_failed"
            d["send_error"] = None if ok else detail
            d["history"].append({"at": now(), "event": event, "by": "inboxflow", "detail": detail})
            self._save()
            return dict(d)

    # -- outbox (demo sender) -------------------------------------------------------------
    def mark_sent(self, req: OutboxRequest) -> dict:
        with self._lock:
            d = self._find(req.draft_id)
            if d["status"] == "sent":
                raise Conflict("draft was already sent")
            if d["status"] != "approved":
                raise Conflict(f"only approved drafts can be sent; this one is {d['status']}")
            if req.to.lower() != d["to"].lower():
                raise Conflict("recipient does not match the approved draft")
            if req.body != d["reply"]:
                raise Conflict("body does not match the approved draft")
            msg = {"id": "m_" + uuid.uuid4().hex[:10], "at": now(), **req.model_dump()}
            self._data["outbox"].append(msg)
            d["status"] = "sent"
            d["sent_at"] = msg["at"]
            d["history"].append({"at": now(), "event": "sent", "by": req.sent_by})
            self._save()
            return msg

    def outbox(self) -> list[dict]:
        with self._lock:
            return list(reversed(self._data["outbox"]))

    # -- alerts ---------------------------------------------------------------------------
    def add_alert(self, req: AlertRequest) -> tuple[dict, bool]:
        with self._lock:
            if req.message_id:
                for a in self._data["alerts"]:
                    if a["message_id"] == req.message_id and a["kind"] == req.kind:
                        return a, False
            alert = {"id": "a_" + uuid.uuid4().hex[:10], "at": now(), **req.model_dump()}
            self._data["alerts"].append(alert)
            self._save()
            return alert, True

    def alerts(self) -> list[dict]:
        with self._lock:
            return list(reversed(self._data["alerts"]))

    def stats(self) -> dict:
        with self._lock:
            by_status: dict[str, int] = {}
            for d in self._data["drafts"]:
                by_status[d["status"]] = by_status.get(d["status"], 0) + 1
            return {"drafts": by_status, "alerts": len(self._data["alerts"]), "sent": len(self._data["outbox"])}


URGENCY_ORDER = {"urgent": 0, "high": 1, "normal": 2, "low": 3}


def _sort_key(d: dict) -> tuple:
    t = d["triage"]
    return (d["status"] != "pending", t["route"] != "escalate", URGENCY_ORDER.get(t["urgency"], 9), d["created_at"])
