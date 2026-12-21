# AI Voice Receptionist & Dispatch Engine

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white) ![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white) ![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white) ![Tests](https://img.shields.io/badge/pytest-23%20passing-34d399) ![Open-Core](https://img.shields.io/badge/architecture-open--core-a78bfa)

An open-core FastAPI service that ingests AI voice receptionist webhooks, verifies HMAC-SHA256 signatures with replay protection, enforces idempotency against duplicate deliveries, runs multi-factor urgency triage, dispatches through pluggable adapters, and exposes a live Operations Console plus Prometheus metrics.

## Architecture

```mermaid
flowchart LR
    V[Voice AI Provider Webhook] -->|POST /webhooks/voice| S[HMAC-SHA256 + Replay Guard]
    S --> I[SQLite Idempotency Ledger]
    I -->|Duplicate| D[Return Cached Record + Increment Dedup Counter]
    I -->|New Call| T[Multi-Factor Triage Engine]
    R[config/triage_rules.json] --> T
    T --> M[Routing Decision + SLA Target]
    M --> C[CRMAdapter]
    M --> P[DispatchAdapter]
    M --> K[CalendarAdapter]
    I --> UI[Web Operations Console /]
    I --> PM[Prometheus /metrics]
```

## Key Capabilities

- **Webhook Security (`security.py`)**: Constant-time HMAC-SHA256 verification over `{timestamp}.{raw_body}` with configurable replay window protection.
- **Idempotency Ledger (`store.py`)**: Thread-safe SQLite call ledger (`:memory:` or disk-backed) that guarantees duplicate webhook retries never double-page dispatch or duplicate CRM records.
- **Explainable Multi-Factor Triage (`triage.py`)**: Rule-driven scoring engine (`config/triage_rules.json`) evaluating emergency signals, escalation requests, booking intent, caller engagement duration, spam patterns, and after-hours multipliers. Outputs one of five routing decisions (`EMERGENCY_DISPATCH`, `PRIORITY_CALLBACK`, `HUMAN_ESCALATION`, `STANDARD_BOOKING`, `SPAM_FILTER`) with an SLA target and step-by-step scoring trace.
- **Interactive Web Operations Console (`/`)**: Zero-build dark-mode dashboard with live KPI cards, one-click synthetic call simulators, and expandable JSON routing traces.
- **Observability (`/healthz`, `/metrics`)**: Health probe and Prometheus-compatible counter and gauge exposition.

## API Endpoints

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/` | Interactive Web Operations Console |
| `POST` | `/webhooks/voice` | Receive and route an AI voice webhook (HMAC-verified when `VOICE_WEBHOOK_SECRET` is set) |
| `POST` | `/api/simulate` | Trigger a realistic synthetic call scenario (`emergency`, `standard`, `after_hours`, `escalation`, `spam`) |
| `GET` | `/api/calls` | List processed calls with optional `decision` filter and `limit` |
| `GET` | `/api/calls/{call_id}` | Retrieve a single call record with full scoring trace and adapter actions |
| `GET` | `/api/stats` | JSON snapshot of KPI counters and decision breakdown |
| `GET` | `/healthz` | Service health and ledger status |
| `GET` | `/metrics` | Prometheus text-format metrics |

## Open-Core Boundary

This public repository ships the complete routing engine, security primitives, idempotency ledger, observability endpoints, and interactive dashboard with deterministic mock adapters (`adapters/mock.py`).

Proprietary production assets are kept outside the public core behind the abstract interfaces in `adapters/base.py` and stubbed in `adapters/enterprise_stub.py`:

- Live CRM OAuth/API sync connectors and custom pipeline field mappings
- Live SMS, voice transfer, and on-call paging dispatch providers
- Real-time technician territory and calendar slot reservation integrations
- Vertical-specific voice AI system prompts and objection-handling playbooks

## Quickstart

```bash
pip install -r requirements.txt
PYTHONPATH=src uvicorn voice_router.api:app --reload --port 8000
```

Open `http://localhost:8000` to use the Operations Console, or run the test suite:

```bash
PYTHONPATH=src pytest -v
```

Or run with Docker:

```bash
docker compose up --build
```
