from __future__ import annotations

"""Open-Core Enterprise Adapter Stubs.

This module marks the architectural boundary between the open-core routing engine
and private client deployments. Production connectors (live CRM sync, SMS/voice
escalation providers, calendar availability lookups, and vertical-specific voice
agent prompts) implement the base contracts here and are injected at startup.
"""

from voice_router.adapters.base import CalendarAdapter, CRMAdapter, DispatchAdapter
from voice_router.models import DispatchAction, TriageResult, VoiceWebhookPayload


class EnterpriseCRMAdapter(CRMAdapter):
    """Stub for private CRM connector (OAuth/API key auth, custom pipeline mapping)."""

    def upsert_contact_and_note(
        self, payload: VoiceWebhookPayload, triage: TriageResult
    ) -> DispatchAction:
        raise NotImplementedError(
            "Connect your private CRM integration package to enable live contact sync."
        )


class EnterpriseDispatchAdapter(DispatchAdapter):
    """Stub for live SMS/PagerDuty/voice transfer dispatch integration."""

    def notify_dispatch(
        self, payload: VoiceWebhookPayload, triage: TriageResult
    ) -> DispatchAction:
        raise NotImplementedError(
            "Connect your private dispatch provider to enable live on-call paging."
        )


class EnterpriseCalendarAdapter(CalendarAdapter):
    """Stub for live technician territory and calendar slot reservation."""

    def stage_booking(
        self, payload: VoiceWebhookPayload, triage: TriageResult
    ) -> DispatchAction:
        raise NotImplementedError(
            "Connect your private scheduling integration to enable real-time booking."
        )


class EnterpriseVoicePromptProvider:
    """Stub for vertical-specific voice AI system prompts and objection playbooks."""

    def get_system_prompt(self, vertical: str) -> str:
        raise NotImplementedError(
            f"Proprietary voice prompts for vertical '{vertical}' are maintained privately."
        )
