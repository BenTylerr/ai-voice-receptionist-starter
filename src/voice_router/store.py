from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from voice_router.models import CallRecord, MetricsSnapshot, RoutingDecision


class CallLedger:
    """Thread-safe SQLite-backed idempotency store and call ledger."""

    def __init__(self, db_path: str = ":memory:") -> None:
        self._db_path = db_path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._dedup_hits = 0
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS calls (
                    call_id TEXT PRIMARY KEY,
                    decision TEXT NOT NULL,
                    urgency_score INTEGER NOT NULL,
                    latency_ms REAL NOT NULL,
                    processed_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            self._conn.commit()

    def get(self, call_id: str) -> CallRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json FROM calls WHERE call_id = ?",
                (call_id,),
            ).fetchone()
            if not row:
                return None
            return CallRecord.model_validate_json(row["payload_json"])

    def record_dedup_hit(self) -> None:
        with self._lock:
            self._dedup_hits += 1

    def save(self, record: CallRecord) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO calls
                (call_id, decision, urgency_score, latency_ms, processed_at, payload_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    record.call_id,
                    record.triage.decision.value,
                    record.triage.urgency_score,
                    record.latency_ms,
                    record.processed_at.isoformat(),
                    record.model_dump_json(),
                ),
            )
            self._conn.commit()

    def list_calls(
        self,
        *,
        decision: str | None = None,
        limit: int = 50,
    ) -> list[CallRecord]:
        with self._lock:
            if decision:
                rows = self._conn.execute(
                    """
                    SELECT payload_json FROM calls
                    WHERE decision = ?
                    ORDER BY processed_at DESC
                    LIMIT ?
                    """,
                    (decision, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT payload_json FROM calls
                    ORDER BY processed_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [CallRecord.model_validate_json(r["payload_json"]) for r in rows]

    def metrics(self) -> MetricsSnapshot:
        with self._lock:
            total_row = self._conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(AVG(latency_ms), 0.0) AS avg_lat FROM calls"
            ).fetchone()
            decision_rows = self._conn.execute(
                "SELECT decision, COUNT(*) AS cnt FROM calls GROUP BY decision"
            ).fetchall()
            decisions = {d.value: 0 for d in RoutingDecision}
            for r in decision_rows:
                decisions[r["decision"]] = int(r["cnt"])
            return MetricsSnapshot(
                total_calls=int(total_row["cnt"]),
                dedup_hits=self._dedup_hits,
                avg_latency_ms=round(float(total_row["avg_lat"]), 3),
                decisions=decisions,
            )

    def export_json(self, output_path: str | Path) -> Path:
        target = Path(output_path)
        records = [r.model_dump(mode="json") for r in self.list_calls(limit=1000)]
        target.write_text(json.dumps(records, indent=2), encoding="utf-8")
        return target

    def clear(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM calls")
            self._conn.commit()
            self._dedup_hits = 0

    def close(self) -> None:
        with self._lock:
            self._conn.close()
