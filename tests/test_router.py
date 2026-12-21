from __future__ import annotations

import json
import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from voice_router.adapters.enterprise_stub import (
    EnterpriseCalendarAdapter,
    EnterpriseCRMAdapter,
    EnterpriseDispatchAdapter,
    EnterpriseVoicePromptProvider,
)
from voice_router.api import VoiceRouterService, create_app
from voice_router.models import RoutingDecision, VoiceWebhookPayload
from voice_router.security import compute_signature, verify_webhook_signature
from voice_router.store import CallLedger
from voice_router.triage import TriageEngine


def _make_payload(
    *,
    call_id: str = "call-001",
    transcript: str = "I want to schedule an appointment for an estimate.",
    hour_utc: int = 15,
    duration: int = 60,
) -> dict[str, object]:
    return {
        "call_id": call_id,
        "caller_name": "Jordan Rivera",
        "caller_phone": "+1-555-0104",
        "caller_email": "jordan.rivera@example.com",
        "service_zip": "33602",
        "call_duration_seconds": duration,
        "transcript": transcript,
        "received_at": datetime(2026, 12, 21, hour_utc, 15, 0, tzinfo=timezone.utc).isoformat(),
    }


class TestSecurity:
    def test_valid_hmac_signature(self) -> None:
        secret = "top-secret-key"
        ts = str(int(time.time()))
        body = b'{"call_id":"abc"}'
        sig = compute_signature(secret, ts, body)
        ok, reason = verify_webhook_signature(
            secret=secret,
            raw_body=body,
            signature_header=f"sha256={sig}",
            timestamp_header=ts,
        )
        assert ok is True
        assert reason == "verified"

    def test_invalid_hmac_signature_rejected(self) -> None:
        ts = str(int(time.time()))
        ok, reason = verify_webhook_signature(
            secret="secret-a",
            raw_body=b"{}",
            signature_header="sha256=deadbeef",
            timestamp_header=ts,
        )
        assert ok is False
        assert reason == "signature_mismatch"

    def test_replay_window_rejects_old_timestamp(self) -> None:
        secret = "secret-a"
        old_ts = str(1_700_000_000)
        body = b"{}"
        sig = compute_signature(secret, old_ts, body)
        ok, reason = verify_webhook_signature(
            secret=secret,
            raw_body=body,
            signature_header=sig,
            timestamp_header=old_ts,
            replay_window_seconds=300,
            now_epoch=1_700_000_500,
        )
        assert ok is False
        assert reason == "timestamp_outside_replay_window"

    def test_missing_headers_rejected_when_secret_enabled(self) -> None:
        ok, reason = verify_webhook_signature(
            secret="secret-a",
            raw_body=b"{}",
            signature_header=None,
            timestamp_header=None,
        )
        assert ok is False
        assert reason == "missing_signature_or_timestamp_header"

    def test_non_integer_timestamp_rejected(self) -> None:
        ok, reason = verify_webhook_signature(
            secret="secret-a",
            raw_body=b"{}",
            signature_header="abc",
            timestamp_header="not-a-timestamp",
        )
        assert ok is False
        assert reason == "invalid_timestamp_header"


class TestTriageEngine:
    def setup_method(self) -> None:
        self.engine = TriageEngine()

    def test_emergency_dispatch_decision(self) -> None:
        payload = VoiceWebhookPayload.model_validate(
            _make_payload(
                transcript="Burst pipe flooding the hallway, water everywhere emergency!",
                hour_utc=23,
                duration=110,
            )
        )
        res = self.engine.evaluate(payload)
        assert res.decision == RoutingDecision.EMERGENCY_DISPATCH
        assert res.urgency_score >= 80
        assert res.sla_minutes == 5
        assert res.after_hours is True
        assert len(res.trace) >= 3

    def test_spam_filter_overrides_everything(self) -> None:
        payload = VoiceWebhookPayload.model_validate(
            _make_payload(transcript="Calling about your google listing and seo services.")
        )
        res = self.engine.evaluate(payload)
        assert res.decision == RoutingDecision.SPAM_FILTER
        assert res.urgency_score == 0
        assert res.sla_minutes == 0

    def test_human_escalation_decision(self) -> None:
        payload = VoiceWebhookPayload.model_validate(
            _make_payload(
                transcript="I have a billing dispute and need to speak to a manager right away.",
                hour_utc=15,
            )
        )
        res = self.engine.evaluate(payload)
        assert res.decision == RoutingDecision.HUMAN_ESCALATION
        assert res.sla_minutes == 15

    def test_standard_booking_decision(self) -> None:
        payload = VoiceWebhookPayload.model_validate(
            _make_payload(
                transcript="Hi, I would like to schedule an appointment for a routine inspection.",
                hour_utc=15,
                duration=45,
            )
        )
        res = self.engine.evaluate(payload)
        assert res.decision == RoutingDecision.STANDARD_BOOKING
        assert res.after_hours is False
        assert res.sla_minutes == 120

    def test_after_hours_priority_callback(self) -> None:
        payload = VoiceWebhookPayload.model_validate(
            _make_payload(
                transcript="Need an urgent quote and appointment first thing tomorrow.",
                hour_utc=3,
                duration=100,
            )
        )
        res = self.engine.evaluate(payload)
        assert res.decision == RoutingDecision.PRIORITY_CALLBACK
        assert res.after_hours is True
        assert any(step.rule == "after_hours_boost" for step in res.trace)


class TestAPIAndIdempotency:
    def test_webhook_idempotency_blocks_duplicate_dispatch(self) -> None:
        svc = VoiceRouterService(ledger=CallLedger(":memory:"), webhook_secret="")
        client = TestClient(create_app(svc))
        payload = _make_payload(
            call_id="dup-call-42",
            transcript="Burst pipe flooding the basement, emergency help!",
            hour_utc=23,
        )

        r1 = client.post("/webhooks/voice", json=payload)
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["deduplicated"] is False
        assert d1["triage"]["decision"] == "EMERGENCY_DISPATCH"
        assert len(svc.dispatch_adapter.alerts) == 1  # type: ignore[attr-defined]

        r2 = client.post("/webhooks/voice", json=payload)
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["deduplicated"] is True
        assert len(svc.dispatch_adapter.alerts) == 1  # type: ignore[attr-defined]
        assert svc.ledger.metrics().dedup_hits == 1

    def test_webhook_enforces_hmac_when_secret_configured(self) -> None:
        secret = "prod-webhook-secret"
        svc = VoiceRouterService(ledger=CallLedger(":memory:"), webhook_secret=secret)
        client = TestClient(create_app(svc))
        body = json.dumps(_make_payload(call_id="signed-001")).encode("utf-8")

        r_fail = client.post("/webhooks/voice", content=body, headers={"Content-Type": "application/json"})
        assert r_fail.status_code == 401

        ts = str(int(time.time()))
        sig = compute_signature(secret, ts, body)
        r_ok = client.post(
            "/webhooks/voice",
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Webhook-Timestamp": ts,
                "X-Webhook-Signature": f"sha256={sig}",
            },
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["call_id"] == "signed-001"

    def test_spam_call_does_not_create_crm_or_dispatch_actions(self) -> None:
        svc = VoiceRouterService(ledger=CallLedger(":memory:"), webhook_secret="")
        client = TestClient(create_app(svc))
        r = client.post(
            "/webhooks/voice",
            json=_make_payload(call_id="spam-01", transcript="Offering extended car warranty today!"),
        )
        assert r.status_code == 200
        assert r.json()["triage"]["decision"] == "SPAM_FILTER"
        assert r.json()["actions"] == []

    def test_standard_booking_stages_calendar_and_crm(self) -> None:
        svc = VoiceRouterService(ledger=CallLedger(":memory:"), webhook_secret="")
        client = TestClient(create_app(svc))
        r = client.post(
            "/webhooks/voice",
            json=_make_payload(
                call_id="book-01",
                transcript="Hello, I want to book an inspection appointment next Tuesday.",
                hour_utc=15,
            ),
        )
        assert r.status_code == 200
        adapters = [a["adapter"] for a in r.json()["actions"]]
        assert "mock_crm" in adapters
        assert "mock_calendar" in adapters

    @pytest.mark.parametrize(
        "scenario,expected_decision",
        [
            ("emergency", "EMERGENCY_DISPATCH"),
            ("standard", "STANDARD_BOOKING"),
            ("after_hours", "PRIORITY_CALLBACK"),
            ("escalation", "HUMAN_ESCALATION"),
            ("spam", "SPAM_FILTER"),
        ],
    )
    def test_simulate_scenarios(self, scenario: str, expected_decision: str) -> None:
        svc = VoiceRouterService(ledger=CallLedger(":memory:"), webhook_secret="")
        client = TestClient(create_app(svc))
        r = client.post("/api/simulate", json={"scenario": scenario})
        assert r.status_code == 200
        assert r.json()["triage"]["decision"] == expected_decision

    def test_simulate_unknown_scenario_returns_400(self) -> None:
        client = TestClient(create_app(VoiceRouterService(ledger=CallLedger(":memory:"), webhook_secret="")))
        r = client.post("/api/simulate", json={"scenario": "nonexistent"})
        assert r.status_code == 400

    def test_list_and_get_calls(self) -> None:
        client = TestClient(create_app(VoiceRouterService(ledger=CallLedger(":memory:"), webhook_secret="")))
        created = client.post("/api/simulate", json={"scenario": "emergency"}).json()
        call_id = created["call_id"]

        listed = client.get("/api/calls?decision=EMERGENCY_DISPATCH")
        assert listed.status_code == 200
        assert any(c["call_id"] == call_id for c in listed.json())

        fetched = client.get(f"/api/calls/{call_id}")
        assert fetched.status_code == 200
        assert fetched.json()["call_id"] == call_id

        missing = client.get("/api/calls/does-not-exist")
        assert missing.status_code == 404

    def test_healthz_metrics_and_dashboard_html(self) -> None:
        client = TestClient(create_app(VoiceRouterService(ledger=CallLedger(":memory:"), webhook_secret="")))
        client.post("/api/simulate", json={"scenario": "emergency"})

        health = client.get("/healthz")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert health.json()["calls_recorded"] == 1

        metrics = client.get("/metrics")
        assert metrics.status_code == 200
        assert "voice_router_calls_total 1" in metrics.text
        assert 'voice_router_decision_total{decision="EMERGENCY_DISPATCH"} 1' in metrics.text

        home = client.get("/")
        assert home.status_code == 200
        assert "AI Voice Receptionist" in home.text

    def test_enterprise_stubs_raise_not_implemented(self) -> None:
        payload = VoiceWebhookPayload.model_validate(_make_payload())
        triage = TriageEngine().evaluate(payload)
        with pytest.raises(NotImplementedError):
            EnterpriseCRMAdapter().upsert_contact_and_note(payload, triage)
        with pytest.raises(NotImplementedError):
            EnterpriseDispatchAdapter().notify_dispatch(payload, triage)
        with pytest.raises(NotImplementedError):
            EnterpriseCalendarAdapter().stage_booking(payload, triage)
        with pytest.raises(NotImplementedError):
            EnterpriseVoicePromptProvider().get_system_prompt("home_services")
