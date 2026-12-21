from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from voice_router.models import (
    RoutingDecision,
    ScoringStep,
    TriageResult,
    VoiceWebhookPayload,
)

DEFAULT_RULES_PATH = Path(__file__).resolve().parents[2] / "config" / "triage_rules.json"


class TriageEngine:
    """Multi-factor urgency and intent triage engine driven by JSON rules."""

    def __init__(self, rules_path: Path | str | None = None) -> None:
        path = Path(rules_path) if rules_path else DEFAULT_RULES_PATH
        self.rules: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))

    def _is_after_hours(self, hour_utc: int) -> bool:
        cfg = self.rules.get("after_hours", {})
        start = int(cfg.get("start_hour_utc", 22))
        end = int(cfg.get("end_hour_utc", 12))
        if start > end:
            return hour_utc >= start or hour_utc < end
        return start <= hour_utc < end

    def evaluate(self, payload: VoiceWebhookPayload) -> TriageResult:
        text = payload.transcript.lower()
        trace: list[ScoringStep] = []
        matched: list[str] = []
        score = 0

        # 1. Spam check first
        for spam_term in self.rules.get("spam_keywords", []):
            if spam_term.lower() in text:
                matched.append(f"spam:{spam_term}")
                trace.append(
                    ScoringStep(
                        rule="spam_filter",
                        delta=0,
                        reason=f"Matched spam pattern '{spam_term}'",
                    )
                )
                return TriageResult(
                    decision=RoutingDecision.SPAM_FILTER,
                    urgency_score=0,
                    intent="spam_or_solicitation",
                    sla_minutes=int(self.rules["sla_minutes"]["SPAM_FILTER"]),
                    after_hours=self._is_after_hours(payload.received_at.hour),
                    matched_signals=matched,
                    trace=trace,
                )

        # 2. Emergency keyword weights
        emergency_score = 0
        for kw, weight in self.rules.get("emergency_keywords", {}).items():
            if kw.lower() in text:
                w = int(weight)
                score += w
                emergency_score += w
                matched.append(f"emergency:{kw}")
                trace.append(
                    ScoringStep(
                        rule="emergency_keyword",
                        delta=w,
                        reason=f"Transcript mentions '{kw}'",
                    )
                )

        # 3. Escalation keyword weights
        escalation_hits = 0
        for kw, weight in self.rules.get("escalation_keywords", {}).items():
            if kw.lower() in text:
                w = int(weight)
                score += w
                escalation_hits += 1
                matched.append(f"escalation:{kw}")
                trace.append(
                    ScoringStep(
                        rule="escalation_keyword",
                        delta=w,
                        reason=f"Transcript requests escalation via '{kw}'",
                    )
                )

        # 4. Standard booking signals (capped so routine multi-keyword bookings stay standard)
        booking_hits = 0
        booking_score = 0
        booking_cap = int(self.rules.get("booking_score_cap", 35))
        for kw, weight in self.rules.get("booking_keywords", {}).items():
            if kw.lower() in text:
                w = int(weight)
                allowed = max(0, min(w, booking_cap - booking_score))
                booking_hits += 1
                matched.append(f"booking:{kw}")
                if allowed > 0:
                    booking_score += allowed
                    score += allowed
                    trace.append(
                        ScoringStep(
                            rule="booking_keyword",
                            delta=allowed,
                            reason=f"Transcript indicates booking intent via '{kw}'",
                        )
                    )

        # 5. Call duration engagement boost
        if payload.call_duration_seconds >= 90 and score > 0:
            score += 10
            trace.append(
                ScoringStep(
                    rule="engaged_caller",
                    delta=10,
                    reason="Call duration >= 90s indicates substantive inquiry",
                )
            )

        # 6. After-hours boost
        after_hours = self._is_after_hours(payload.received_at.hour)
        if after_hours and score > 0:
            boost = int(self.rules.get("after_hours", {}).get("urgency_boost", 15))
            score += boost
            trace.append(
                ScoringStep(
                    rule="after_hours_boost",
                    delta=boost,
                    reason="Call received outside standard dispatch hours",
                )
            )

        score = max(0, min(100, score))
        thresholds = self.rules.get("thresholds", {})

        if (
            emergency_score >= int(thresholds.get("emergency_signal_min", 40))
            and score >= int(thresholds.get("emergency_dispatch", 80))
        ):
            decision = RoutingDecision.EMERGENCY_DISPATCH
            intent = "emergency_service"
        elif escalation_hits > 0 and score >= int(thresholds.get("human_escalation", 40)):
            decision = RoutingDecision.HUMAN_ESCALATION
            intent = "account_or_supervisor_escalation"
        elif score >= int(thresholds.get("priority_callback", 48)):
            decision = RoutingDecision.PRIORITY_CALLBACK
            intent = "high_priority_service_request"
        elif booking_hits > 0 or score >= int(thresholds.get("standard_booking", 15)):
            decision = RoutingDecision.STANDARD_BOOKING
            intent = "appointment_or_quote"
        else:
            decision = RoutingDecision.PRIORITY_CALLBACK if after_hours else RoutingDecision.STANDARD_BOOKING
            intent = "general_inquiry"

        sla_minutes = int(self.rules.get("sla_minutes", {}).get(decision.value, 60))
        return TriageResult(
            decision=decision,
            urgency_score=score,
            intent=intent,
            sla_minutes=sla_minutes,
            after_hours=after_hours,
            matched_signals=matched,
            trace=trace,
        )
