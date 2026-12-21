from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from pydantic import BaseModel, Field


class RoutingDecision(str, Enum):
    EMERGENCY_DISPATCH = "EMERGENCY_DISPATCH"
    PRIORITY_CALLBACK = "PRIORITY_CALLBACK"
    STANDARD_BOOKING = "STANDARD_BOOKING"
    HUMAN_ESCALATION = "HUMAN_ESCALATION"
    SPAM_FILTER = "SPAM_FILTER"


class VoiceWebhookPayload(BaseModel):
    call_id: str = Field(..., min_length=3, max_length=128)
    caller_name: str = Field(default="Unknown Caller", max_length=120)
    caller_phone: str = Field(..., min_length=7, max_length=32)
    caller_email: str | None = Field(default=None, max_length=160)
    transcript: str = Field(..., min_length=1, max_length=8000)
    call_duration_seconds: int = Field(default=60, ge=0, le=7200)
    service_zip: str | None = Field(default=None, max_length=16)
    received_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: dict[str, Any] = Field(default_factory=dict)


class ScoringStep(BaseModel):
    rule: str
    delta: int
    reason: str


class TriageResult(BaseModel):
    decision: RoutingDecision
    urgency_score: int = Field(..., ge=0, le=100)
    intent: str
    sla_minutes: int = Field(..., ge=0)
    after_hours: bool
    matched_signals: list[str] = Field(default_factory=list)
    trace: list[ScoringStep] = Field(default_factory=list)


class DispatchAction(BaseModel):
    adapter: str
    action: str
    status: str
    reference_id: str
    detail: str


class CallRecord(BaseModel):
    call_id: str
    caller_name: str
    caller_phone: str
    caller_email: str | None = None
    service_zip: str | None = None
    transcript: str
    received_at: datetime
    processed_at: datetime
    latency_ms: float
    deduplicated: bool = False
    triage: TriageResult
    actions: list[DispatchAction] = Field(default_factory=list)


class SimulationRequest(BaseModel):
    scenario: str = Field(
        default="emergency",
        description="One of: emergency, standard, after_hours, escalation, spam",
    )


class MetricsSnapshot(BaseModel):
    total_calls: int
    dedup_hits: int
    avg_latency_ms: float
    decisions: dict[str, int]
