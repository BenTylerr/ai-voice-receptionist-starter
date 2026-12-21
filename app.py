"""Bland AI voice receptionist webhook router.

Receives end-of-call webhooks from a Bland AI voice agent, turns the
transcript into a structured lead, scores it, and routes it to one of
three places: a CRM sync, a booking request, or the human escalation
queue. Every side effect is keyed by call_id so webhook retries do not
create duplicate CRM records.

Run locally:
    uvicorn app:app --reload
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("voice-router")

WEBHOOK_SECRET = os.getenv("BLAND_WEBHOOK_SECRET", "")
DB_PATH = os.getenv("ROUTER_DB_PATH", "router.db")
QUALIFIED_THRESHOLD = int(os.getenv("QUALIFIED_THRESHOLD", "60"))

Intent = Literal[
    "emergency",
    "booking",
    "quote",
    "reschedule",
    "billing",
    "complaint",
    "general",
]
Route = Literal["human_escalation", "booking_request", "crm_sync", "nurture"]


# ---------------------------------------------------------------------------
# Keyword rules. Kept in plain data so a non-developer can tune them.
# ---------------------------------------------------------------------------

INTENT_KEYWORDS: dict[Intent, list[str]] = {
    "emergency": [
        "emergency", "urgent", "asap", "right away", "flooding", "flooded",
        "no heat", "no power", "gas smell", "leak", "leaking", "burst",
    ],
    "complaint": ["complaint", "unhappy", "terrible", "refund", "manager", "speak to someone"],
    "reschedule": ["reschedule", "move my appointment", "change my appointment", "cancel"],
    "booking": ["book", "schedule", "appointment", "come out", "availability", "available"],
    "quote": ["quote", "estimate", "how much", "price", "pricing", "cost"],
    "billing": ["invoice", "bill", "payment", "charge", "charged"],
}

# Checked in this order. The first intent with a keyword hit wins, so a
# caller who says "I need a quote, it's urgent" is treated as an emergency.
INTENT_PRIORITY: list[Intent] = [
    "emergency", "complaint", "reschedule", "booking", "quote", "billing",
]

SERVICE_KEYWORDS = [
    "repair", "install", "installation", "maintenance", "inspection",
    "cleaning", "replacement", "service call", "tune up", "tune-up",
]

URGENCY_KEYWORDS = ["today", "tonight", "tomorrow", "this week", "as soon as possible"]

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


# ---------------------------------------------------------------------------
# Payload models. Bland sends more fields than we use; extras are ignored.
# ---------------------------------------------------------------------------

class TranscriptTurn(BaseModel):
    user: str | None = None  # "user" is the caller, "assistant" is the agent
    text: str = ""


class CallWebhook(BaseModel):
    call_id: str = Field(min_length=1)
    from_number: str | None = Field(default=None, alias="from")
    to_number: str | None = Field(default=None, alias="to")
    call_length: float | None = None
    completed: bool | None = None
    concatenated_transcript: str | None = None
    transcripts: list[TranscriptTurn] = Field(default_factory=list)
    summary: str | None = None
    variables: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True, "extra": "ignore"}

    def caller_text(self) -> str:
        """Text spoken by the caller only, falling back to the full transcript."""
        caller_turns = [t.text for t in self.transcripts if (t.user or "").lower() == "user"]
        if caller_turns:
            return " ".join(caller_turns).strip()
        return (self.concatenated_transcript or "").strip()


class LeadRecord(BaseModel):
    call_id: str
    name: str | None
    phone: str | None
    email: str | None
    intent: Intent
    service: str | None
    urgency: Literal["urgent", "soon", "normal"]
    score: int
    route: Route
    reasons: list[str]
    summary: str | None
    received_at: str


# ---------------------------------------------------------------------------
# Storage. SQLite keeps the demo dependency free; swap for Postgres in prod.
# ---------------------------------------------------------------------------

_lock = threading.Lock()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS calls (
            call_id TEXT PRIMARY KEY,
            payload_hash TEXT NOT NULL,
            route TEXT NOT NULL,
            lead_json TEXT NOT NULL,
            received_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS escalation_queue (
            call_id TEXT PRIMARY KEY,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL
        )
        """
    )
    return conn


# ---------------------------------------------------------------------------
# Extraction, scoring, routing
# ---------------------------------------------------------------------------

def _find(keywords: list[str], text: str) -> str | None:
    for kw in keywords:
        if re.search(r"\b" + re.escape(kw) + r"\b", text):
            return kw
    return None


def extract_intent(text: str) -> tuple[Intent, str | None]:
    lowered = text.lower()
    for intent in INTENT_PRIORITY:
        hit = _find(INTENT_KEYWORDS[intent], lowered)
        if hit:
            return intent, hit
    return "general", None


def extract_contact(call: CallWebhook) -> dict[str, str | None]:
    """Prefer fields the agent collected (variables), fall back to the transcript."""
    v = call.variables
    text = call.caller_text()
    email = v.get("email") or (EMAIL_RE.search(text).group(0) if EMAIL_RE.search(text) else None)
    phone = v.get("phone") or call.from_number
    name = v.get("name") or v.get("caller_name")
    return {"name": name, "phone": phone, "email": email}


def score_lead(call: CallWebhook) -> LeadRecord:
    text = call.caller_text()
    lowered = text.lower()
    contact = extract_contact(call)
    intent, intent_hit = extract_intent(text)
    service = _find(SERVICE_KEYWORDS, lowered)

    reasons: list[str] = []
    score = 0

    intent_points = {
        "emergency": 40, "booking": 35, "quote": 30, "reschedule": 15,
        "billing": 5, "complaint": 0, "general": 0,
    }
    score += intent_points[intent]
    if intent_hit:
        reasons.append(f"intent '{intent}' matched '{intent_hit}'")

    if contact["phone"]:
        score += 15
        reasons.append("phone number on file")
    if contact["email"]:
        score += 10
        reasons.append("email captured")
    if contact["name"]:
        score += 5
        reasons.append("name captured")
    if service:
        score += 15
        reasons.append(f"service mentioned: '{service}'")

    if intent == "emergency":
        urgency = "urgent"
    elif _find(URGENCY_KEYWORDS, lowered):
        urgency = "soon"
        score += 10
        reasons.append("near-term timing mentioned")
    else:
        urgency = "normal"

    if (call.call_length or 0) >= 1.0:
        score += 5
        reasons.append("call lasted a minute or more")

    score = max(0, min(score, 100))

    # Routing. Anything that needs a person goes to the escalation queue first.
    if intent == "emergency":
        route: Route = "human_escalation"
        reasons.append("emergency calls always go to a person")
    elif intent == "complaint":
        route = "human_escalation"
        reasons.append("complaints always go to a person")
    elif intent in ("booking", "reschedule") and score >= QUALIFIED_THRESHOLD:
        route = "booking_request"
    elif score >= QUALIFIED_THRESHOLD:
        route = "crm_sync"
    else:
        route = "nurture"
        reasons.append(f"score below qualified threshold ({QUALIFIED_THRESHOLD})")

    return LeadRecord(
        call_id=call.call_id,
        name=contact["name"],
        phone=contact["phone"],
        email=contact["email"],
        intent=intent,
        service=service,
        urgency=urgency,
        score=score,
        route=route,
        reasons=reasons,
        summary=call.summary,
        received_at=datetime.now(timezone.utc).isoformat(),
    )


# ---------------------------------------------------------------------------
# Side effects. These are stubs that log what they would send. Replace the
# body of each function with the real CRM or calendar API call.
# ---------------------------------------------------------------------------

def push_to_crm(lead: LeadRecord) -> dict[str, Any]:
    idempotency_key = f"bland-call-{lead.call_id}"
    log.info("CRM upsert lead=%s key=%s route=%s", lead.call_id, idempotency_key, lead.route)
    return {"idempotency_key": idempotency_key, "status": "staged"}


def create_booking_request(lead: LeadRecord) -> dict[str, Any]:
    log.info("Booking request staged for call=%s", lead.call_id)
    return {"call_id": lead.call_id, "status": "pending_confirmation"}


def notify_on_call(lead: LeadRecord) -> dict[str, Any]:
    log.warning("Escalation queued for call=%s intent=%s", lead.call_id, lead.intent)
    return {"call_id": lead.call_id, "status": "queued_for_human"}


def verify_signature(raw_body: bytes, signature: str | None) -> bool:
    if not WEBHOOK_SECRET:
        return True  # signature check disabled when no secret is configured
    if not signature:
        return False
    expected = hmac.new(WEBHOOK_SECRET.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip())


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

app = FastAPI(title="AI Voice Receptionist Router", version="1.0.0")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/webhooks/bland")
async def bland_webhook(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if not verify_signature(raw, request.headers.get("x-webhook-signature")):
        raise HTTPException(status_code=401, detail="invalid signature")

    try:
        call = CallWebhook.model_validate_json(raw)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"invalid payload: {exc}") from exc

    payload_hash = hashlib.sha256(raw).hexdigest()

    with _lock, _connect() as conn:
        existing = conn.execute(
            "SELECT lead_json FROM calls WHERE call_id = ?", (call.call_id,)
        ).fetchone()
        if existing:
            lead = json.loads(existing["lead_json"])
            return {"duplicate": True, "call_id": call.call_id, "route": lead["route"], "lead": lead}

        lead = score_lead(call)
        conn.execute(
            "INSERT INTO calls (call_id, payload_hash, route, lead_json, received_at) VALUES (?, ?, ?, ?, ?)",
            (lead.call_id, payload_hash, lead.route, lead.model_dump_json(), lead.received_at),
        )
        if lead.route == "human_escalation":
            conn.execute(
                "INSERT OR IGNORE INTO escalation_queue (call_id, reason, created_at) VALUES (?, ?, ?)",
                (lead.call_id, f"{lead.intent} call", lead.received_at),
            )

    actions: dict[str, Any] = {"crm": push_to_crm(lead)}
    if lead.route == "booking_request":
        actions["booking"] = create_booking_request(lead)
    elif lead.route == "human_escalation":
        actions["escalation"] = notify_on_call(lead)

    return {"duplicate": False, "call_id": lead.call_id, "route": lead.route,
            "lead": lead.model_dump(), "actions": actions}


@app.get("/escalations")
def list_escalations() -> list[dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT call_id, reason, status, created_at FROM escalation_queue ORDER BY created_at"
        ).fetchall()
    return [dict(r) for r in rows]


@app.get("/calls/{call_id}")
def get_call(call_id: str) -> dict[str, Any]:
    with _connect() as conn:
        row = conn.execute("SELECT lead_json FROM calls WHERE call_id = ?", (call_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="call not found")
    return json.loads(row["lead_json"])
