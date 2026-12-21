from __future__ import annotations

import uuid

from voice_router.adapters.base import CalendarAdapter, CRMAdapter, DispatchAdapter
from voice_router.models import DispatchAction, TriageResult, VoiceWebhookPayload


class MockCRMAdapter(CRMAdapter):
    """In-memory synthetic CRM adapter for local development, demos, and CI."""

    def __init__(self) -> None:
        self.contacts: dict[str, dict[str, str]] = {}

    def upsert_contact_and_note(
        self, payload: VoiceWebhookPayload, triage: TriageResult
    ) -> DispatchAction:
        ref_id = f"crm-{uuid.uuid5(uuid.NAMESPACE_DNS, payload.caller_phone).hex[:10]}"
        self.contacts[ref_id] = {
            "name": payload.caller_name,
            "phone": payload.caller_phone,
            "decision": triage.decision.value,
        }
        return DispatchAction(
            adapter="mock_crm",
            action="upsert_contact_and_call_note",
            status="completed",
            reference_id=ref_id,
            detail=f"Synced contact '{payload.caller_name}' with intent '{triage.intent}'",
        )


class MockDispatchAdapter(DispatchAdapter):
    """In-memory synthetic dispatch adapter for emergency and escalation alerts."""

    def __init__(self) -> None:
        self.alerts: list[dict[str, str]] = []

    def notify_dispatch(
        self, payload: VoiceWebhookPayload, triage: TriageResult
    ) -> DispatchAction:
        ref_id = f"disp-{uuid.uuid4().hex[:8]}"
        self.alerts.append(
            {
                "ref_id": ref_id,
                "call_id": payload.call_id,
                "decision": triage.decision.value,
                "sla_minutes": str(triage.sla_minutes),
            }
        )
        return DispatchAction(
            adapter="mock_dispatch",
            action="page_on_call_queue",
            status="dispatched",
            reference_id=ref_id,
            detail=f"Dispatched {triage.decision.value} alert (SLA {triage.sla_minutes}m)",
        )


class MockCalendarAdapter(CalendarAdapter):
    """In-memory synthetic calendar adapter for staging booking slots."""

    def __init__(self) -> None:
        self.staged_slots: list[dict[str, str]] = []

    def stage_booking(
        self, payload: VoiceWebhookPayload, triage: TriageResult
    ) -> DispatchAction:
        ref_id = f"cal-{uuid.uuid4().hex[:8]}"
        self.staged_slots.append(
            {
                "ref_id": ref_id,
                "call_id": payload.call_id,
                "zip": payload.service_zip or "unassigned",
            }
        )
        return DispatchAction(
            adapter="mock_calendar",
            action="stage_tentative_slot",
            status="staged",
            reference_id=ref_id,
            detail=f"Staged tentative booking window for ZIP {payload.service_zip or 'TBD'}",
        )
