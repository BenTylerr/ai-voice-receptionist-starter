from __future__ import annotations

import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from voice_router.adapters.base import CalendarAdapter, CRMAdapter, DispatchAdapter
from voice_router.adapters.mock import (
    MockCalendarAdapter,
    MockCRMAdapter,
    MockDispatchAdapter,
)
from voice_router.models import (
    CallRecord,
    DispatchAction,
    RoutingDecision,
    SimulationRequest,
    VoiceWebhookPayload,
)
from voice_router.security import verify_webhook_signature
from voice_router.store import CallLedger
from voice_router.triage import TriageEngine

STATIC_DIR = Path(__file__).resolve().parent / "static"

SIMULATION_SCENARIOS: dict[str, dict[str, object]] = {
    "emergency": {
        "caller_name": "Jordan Rivera",
        "caller_phone": "+1-555-0104",
        "caller_email": "jordan.rivera@example.com",
        "service_zip": "33602",
        "call_duration_seconds": 115,
        "transcript": "We have a burst pipe under the main panel and water everywhere, flooding the hallway. Need emergency help right now.",
        "hour_utc": 23,
    },
    "standard": {
        "caller_name": "Taylor Morgan",
        "caller_phone": "+1-555-0118",
        "caller_email": "taylor.morgan@example.com",
        "service_zip": "32801",
        "call_duration_seconds": 95,
        "transcript": "Hi, I would like to schedule an appointment for a routine inspection and get a quote next week.",
        "hour_utc": 15,
    },
    "after_hours": {
        "caller_name": "Casey Bennett",
        "caller_phone": "+1-555-0129",
        "caller_email": "casey.bennett@example.com",
        "service_zip": "33701",
        "call_duration_seconds": 105,
        "transcript": "Calling after hours because our unit stopped cooling and we need an urgent callback first thing.",
        "hour_utc": 3,
    },
    "escalation": {
        "caller_name": "Alex Patel",
        "caller_phone": "+1-555-0142",
        "caller_email": "alex.patel@example.com",
        "service_zip": "34236",
        "call_duration_seconds": 140,
        "transcript": "I have a billing dispute on last month's invoice and I need to speak to a manager or supervisor today.",
        "hour_utc": 16,
    },
    "spam": {
        "caller_name": "Unknown Caller",
        "caller_phone": "+1-555-0199",
        "caller_email": None,
        "service_zip": None,
        "call_duration_seconds": 18,
        "transcript": "Hello, we are calling about your google listing and offering discounted seo services. Press 1 to lower your ad spend.",
        "hour_utc": 17,
    },
}


class VoiceRouterService:
    """Coordinates signature verification, idempotency, triage, and adapter dispatch."""

    def __init__(
        self,
        *,
        ledger: CallLedger | None = None,
        triage_engine: TriageEngine | None = None,
        crm_adapter: CRMAdapter | None = None,
        dispatch_adapter: DispatchAdapter | None = None,
        calendar_adapter: CalendarAdapter | None = None,
        webhook_secret: str | None = None,
        replay_window_seconds: int = 300,
    ) -> None:
        self.ledger = ledger or CallLedger(os.getenv("VOICE_LEDGER_DB", ":memory:"))
        self.triage_engine = triage_engine or TriageEngine()
        self.crm_adapter = crm_adapter or MockCRMAdapter()
        self.dispatch_adapter = dispatch_adapter or MockDispatchAdapter()
        self.calendar_adapter = calendar_adapter or MockCalendarAdapter()
        self.webhook_secret = (
            webhook_secret
            if webhook_secret is not None
            else os.getenv("VOICE_WEBHOOK_SECRET", "")
        )
        self.replay_window_seconds = replay_window_seconds

    def process_call(self, payload: VoiceWebhookPayload) -> CallRecord:
        existing = self.ledger.get(payload.call_id)
        if existing is not None:
            self.ledger.record_dedup_hit()
            return existing.model_copy(update={"deduplicated": True})

        t0 = time.perf_counter()
        triage = self.triage_engine.evaluate(payload)
        actions: list[DispatchAction] = []

        if triage.decision != RoutingDecision.SPAM_FILTER:
            actions.append(self.crm_adapter.upsert_contact_and_note(payload, triage))

        if triage.decision in {
            RoutingDecision.EMERGENCY_DISPATCH,
            RoutingDecision.HUMAN_ESCALATION,
            RoutingDecision.PRIORITY_CALLBACK,
        }:
            actions.append(self.dispatch_adapter.notify_dispatch(payload, triage))

        if triage.decision == RoutingDecision.STANDARD_BOOKING:
            actions.append(self.calendar_adapter.stage_booking(payload, triage))

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        record = CallRecord(
            call_id=payload.call_id,
            caller_name=payload.caller_name,
            caller_phone=payload.caller_phone,
            caller_email=payload.caller_email,
            service_zip=payload.service_zip,
            transcript=payload.transcript,
            received_at=payload.received_at,
            processed_at=datetime.now(timezone.utc),
            latency_ms=latency_ms,
            deduplicated=False,
            triage=triage,
            actions=actions,
        )
        self.ledger.save(record)
        return record


def create_app(service: VoiceRouterService | None = None) -> FastAPI:
    app = FastAPI(
        title="AI Voice Receptionist & Dispatch Engine",
        version="2.0.0",
        description="Open-core FastAPI webhook router for AI voice triage, idempotency, and dispatch.",
    )
    svc = service or VoiceRouterService()
    app.state.service = svc

    @app.get("/", response_class=HTMLResponse)
    async def console_home() -> HTMLResponse:
        html_path = STATIC_DIR / "index.html"
        return HTMLResponse(content=html_path.read_text(encoding="utf-8"))

    @app.get("/healthz")
    async def healthz() -> dict[str, object]:
        snap = svc.ledger.metrics()
        return {
            "status": "ok",
            "service": "ai-voice-receptionist-starter",
            "version": "2.0.0",
            "signature_verification": bool(svc.webhook_secret),
            "calls_recorded": snap.total_calls,
        }

    @app.get("/metrics", response_class=PlainTextResponse)
    async def prometheus_metrics() -> PlainTextResponse:
        snap = svc.ledger.metrics()
        lines = [
            "# HELP voice_router_calls_total Total unique voice calls processed",
            "# TYPE voice_router_calls_total counter",
            f"voice_router_calls_total {snap.total_calls}",
            "# HELP voice_router_dedup_hits_total Total duplicate webhook deliveries suppressed",
            "# TYPE voice_router_dedup_hits_total counter",
            f"voice_router_dedup_hits_total {snap.dedup_hits}",
            "# HELP voice_router_triage_latency_ms_avg Average triage and dispatch latency in ms",
            "# TYPE voice_router_triage_latency_ms_avg gauge",
            f"voice_router_triage_latency_ms_avg {snap.avg_latency_ms}",
            "# HELP voice_router_decision_total Calls routed per decision category",
            "# TYPE voice_router_decision_total counter",
        ]
        for decision, count in sorted(snap.decisions.items()):
            lines.append(f'voice_router_decision_total{{decision="{decision}"}} {count}')
        return PlainTextResponse("\n".join(lines) + "\n")

    @app.post("/webhooks/voice", response_model=CallRecord)
    async def receive_voice_webhook(
        request: Request,
        x_webhook_signature: str | None = Header(default=None),
        x_webhook_timestamp: str | None = Header(default=None),
    ) -> CallRecord:
        raw_body = await request.body()
        if svc.webhook_secret:
            valid, reason = verify_webhook_signature(
                secret=svc.webhook_secret,
                raw_body=raw_body,
                signature_header=x_webhook_signature,
                timestamp_header=x_webhook_timestamp,
                replay_window_seconds=svc.replay_window_seconds,
            )
            if not valid:
                raise HTTPException(status_code=401, detail=f"Webhook auth failed: {reason}")

        payload = VoiceWebhookPayload.model_validate_json(raw_body)
        return svc.process_call(payload)

    @app.get("/api/calls", response_model=list[CallRecord])
    async def list_calls(
        decision: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> list[CallRecord]:
        return svc.ledger.list_calls(decision=decision, limit=limit)

    @app.get("/api/calls/{call_id}", response_model=CallRecord)
    async def get_call(call_id: str) -> CallRecord:
        record = svc.ledger.get(call_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Call not found")
        return record

    @app.get("/api/stats")
    async def get_stats() -> dict[str, object]:
        return svc.ledger.metrics().model_dump()

    @app.post("/api/simulate", response_model=CallRecord)
    async def simulate_call(req: SimulationRequest) -> CallRecord:
        key = req.scenario.lower().strip()
        if key not in SIMULATION_SCENARIOS:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown scenario '{req.scenario}'. Choose from: {', '.join(SIMULATION_SCENARIOS)}",
            )
        tpl = SIMULATION_SCENARIOS[key]
        now = datetime.now(timezone.utc).replace(hour=int(tpl["hour_utc"]), minute=15, second=0, microsecond=0)
        payload = VoiceWebhookPayload(
            call_id=f"sim-{key}-{uuid.uuid4().hex[:8]}",
            caller_name=str(tpl["caller_name"]),
            caller_phone=str(tpl["caller_phone"]),
            caller_email=tpl["caller_email"],  # type: ignore[arg-type]
            service_zip=tpl["service_zip"],  # type: ignore[arg-type]
            call_duration_seconds=int(tpl["call_duration_seconds"]),
            transcript=str(tpl["transcript"]),
            received_at=now,
            metadata={"simulated": True, "scenario": key},
        )
        return svc.process_call(payload)

    return app


app = create_app()
