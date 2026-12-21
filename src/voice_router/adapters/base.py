from __future__ import annotations

from abc import ABC, abstractmethod

from voice_router.models import DispatchAction, TriageResult, VoiceWebhookPayload


class CRMAdapter(ABC):
    """Open-core contract for syncing caller records and transcripts into a CRM."""

    @abstractmethod
    def upsert_contact_and_note(
        self, payload: VoiceWebhookPayload, triage: TriageResult
    ) -> DispatchAction:
        raise NotImplementedError


class DispatchAdapter(ABC):
    """Open-core contract for alerting on-call technicians or escalation queues."""

    @abstractmethod
    def notify_dispatch(
        self, payload: VoiceWebhookPayload, triage: TriageResult
    ) -> DispatchAction:
        raise NotImplementedError


class CalendarAdapter(ABC):
    """Open-core contract for staging tentative service appointments."""

    @abstractmethod
    def stage_booking(
        self, payload: VoiceWebhookPayload, triage: TriageResult
    ) -> DispatchAction:
        raise NotImplementedError
